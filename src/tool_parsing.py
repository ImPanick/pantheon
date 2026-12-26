# SPDX-License-Identifier: AGPL-3.0-or-later
"""
tool_parsing.py

Regex-based parsing of tool invocations from LLM response text.
Supports fenced code blocks, [TOOL_CALL] blocks, and XML-style <invoke> blocks.
"""

import ast
import bisect
import json
import logging
import re
from typing import List, Optional, Tuple

from src.agent_tools import ToolBlock, TOOL_TAGS
from src.text_helpers import strip_closed_think_blocks
from src.tool_security import BUILTIN_EMAIL_TOOLS

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Regex patterns
# ---------------------------------------------------------------------------

# Pattern 1: ```bash ... ``` fenced code blocks. The tag may be followed by a
# newline (classic form) or by inline JSON args on the same line
# (```list_email_accounts {}). The same-line part is captured separately
# (group 2) and judged by _fenced_tool_call below — the regex alone only
# requires it to start with { or [; anything else after the tag is a Markdown
# info string (```python title="example.py") and the fence never matches.
# (?![\w-]) keeps the alternation from prefix-matching longer fence tags:
# without it, ```python3 would match as tool "python" with content "3\n..."
# and execute as code.
_TOOL_BLOCK_RE = re.compile(
    r"```(" + "|".join(TOOL_TAGS) + r")(?![\w-])"
    r"[ \t]*([{\[][^\n]*?)?[ \t]*(?=\r?\n|```)\r?\n?([\s\S]*?)```",
    re.IGNORECASE,
)

# `B1306`. The fenced channel could not carry an MCP tool call. `_TOOL_BLOCK_RE`
# above is built once at import from the static `TOOL_TAGS` set, and an MCP tool
# name is minted at runtime from the server's id, so no ```mcp__… fence has ever
# matched it. Measured on this tree with one registered MCP server:
# `parse_tool_blocks` returned `[]` for ```mcp__47a5fba5__lookup_raid and
# `[ToolBlock('web_search', …)]` for the same shape with a built-in name.
#
# That is the shape the fenced prompt asks for, and the fenced channel is the
# ONLY live channel on any route where native schemas are withheld — an Ollama
# endpoint, or (before `tool_schema_offer`) a local OpenAI-compatible server
# whose model name was not on an allowlist. Both channels shut, every MCP tool
# named in the prompt: the owner's report, in two regexes.
#
# No registry is needed to match it. `mcp__{server_id}__{tool_name}` is a fixed
# shape (`FORBIDDEN.md` Part 1), and `split_mcp_tool_name` — the one parser for
# it — is what decides whether a match is really one, so this pattern stays
# deliberately loose and the name rule stays in one place (`Law 7`).
_MCP_TOOL_BLOCK_RE = re.compile(
    r"```(mcp__[A-Za-z0-9][A-Za-z0-9._-]*__[A-Za-z0-9][A-Za-z0-9._-]*)"
    r"[ \t]*\r?\n([\s\S]*?)```",
)


def _fenced_mcp_tool_call(m) -> Optional[Tuple[str, str]]:
    """Classify an `_MCP_TOOL_BLOCK_RE` match: (qualified_name, json_args).

    Shared by `parse_tool_blocks` and `strip_tool_blocks` for the same reason
    `_fenced_tool_call` is: a fence that does not execute is never stripped.
    """
    from src.mcp_manager import split_mcp_tool_name

    name = m.group(1)
    if split_mcp_tool_name(name) is None:
        return None
    body = (m.group(2) or "").strip()
    if not body:
        # A no-arg MCP tool is a real shape; `{}` is what the dispatcher wants.
        return name, "{}"
    try:
        parsed = json.loads(body)
    except (ValueError, TypeError):
        return None
    if not isinstance(parsed, dict):
        return None
    return name, json.dumps(parsed)


def _strip_executed_mcp_fence(m) -> str:
    return "" if _fenced_mcp_tool_call(m) is not None else m.group(0)


# Tags whose fenced content is raw code, not JSON args. Same-line text after
# these tags is Markdown fence metadata on a real language (```bash {title=
# "setup"}), never inline tool args — only the classic tag-then-newline form
# executes for them.
_CODE_FENCE_TAGS = frozenset({"bash", "python"})


def _fenced_tool_call(m) -> Optional[Tuple[str, str]]:
    """Classify a Pattern-1 fence match: (tag, content) when it is an
    executable tool call, None when the fence must stay display text.

    Shared by parse_tool_blocks and strip_tool_blocks so the execute and
    display decisions can never disagree: a fence that doesn't execute is
    never stripped, and vice versa.

    Same-line text after the tag only counts as inline tool args when the
    tag's tool takes JSON args (not a code tag) AND the text is valid
    standalone JSON. ```bash {title="setup"} and ```python {"x": 1} are
    fence attributes on real languages, and {title="x"} on any tag is
    metadata, not arguments — all of those stay visible and inert.
    """
    tag = m.group(1).lower()
    inline = (m.group(2) or "").strip()
    body = (m.group(3) or "").strip()
    if not inline:
        return tag, body
    if tag in _CODE_FENCE_TAGS:
        return None
    # Inline args may continue onto following lines (a JSON object opened on
    # the tag line); the combined text must parse as JSON or nothing runs.
    content = f"{inline}\n{body}" if body else inline
    try:
        json.loads(content)
    except (ValueError, TypeError):
        return None
    return tag, content


def _strip_executed_fence(m) -> str:
    """re.sub callback: remove only fences that parse as tool calls."""
    return "" if _fenced_tool_call(m) is not None else m.group(0)

# Pattern 2: [TOOL_CALL] ... [/TOOL_CALL] blocks (some models use this format)
# Matches: {tool => "shell", args => {--command "ls -la"}} etc.
_TOOL_CALL_RE = re.compile(
    r"\[TOOL_CALL\]\s*\{([\s\S]*?)\}\s*\[/TOOL_CALL\]",
    re.IGNORECASE,
)
# Same delimiters as _TOOL_CALL_RE, split so they can be driven by
# _iter_delimited (a forward-only scan). The closer is `}\s*[/TOOL_CALL]`, so a
# present-but-unmatched `[/TOOL_CALL]` with no inner `}` ahead simply ends the
# scan instead of triggering re.finditer's O(n^2) rescan. See _iter_delimited.
_TOOL_CALL_OPEN_RE = re.compile(r"\[TOOL_CALL\]\s*\{", re.IGNORECASE)
_TOOL_CALL_CLOSE_RE = re.compile(r"\}\s*\[/TOOL_CALL\]", re.IGNORECASE)

# Pattern 3: XML-style tool calls (minimax, some other models)
# <minimax:tool_call><invoke name="bash"><parameter name="command">...</parameter></invoke></minimax:tool_call>
# Also handles: <tool_call><invoke ...>, <function_call><invoke ...>, plain <invoke ...>
_XML_TOOL_CALL_RE = re.compile(
    r"<(?:[\w]+:)?(?:tool_call|function_call)>\s*([\s\S]*?)</(?:[\w]+:)?(?:tool_call|function_call)>",
    re.IGNORECASE,
)
_XML_OPEN_TOOL_CALL_RE = re.compile(
    r"<(?:[\w]+:)?(?:tool_call|function_call)>\s*([\s\S]*)\Z",
    re.IGNORECASE,
)
# _XML_TOOL_CALL_RE's delimiters, split for _iter_delimited's forward-only scan.
_XML_TOOL_CALL_OPEN_RE = re.compile(
    r"<(?:[\w]+:)?(?:tool_call|function_call)>\s*",
    re.IGNORECASE,
)
_XML_TOOL_CALL_CLOSE_RE = re.compile(
    r"</(?:[\w]+:)?(?:tool_call|function_call)>",
    re.IGNORECASE,
)
_XML_INVOKE_RE = re.compile(
    r'<invoke\s+name=["\'](\w+)["\']>\s*([\s\S]*?)</invoke>',
    re.IGNORECASE,
)
_XML_PARAM_RE = re.compile(
    r'<parameter\s+name=["\'](\w+)["\']>([\s\S]*?)</parameter>',
    re.IGNORECASE,
)
_XML_DIRECT_TOOL_RE = re.compile(
    r"<\s*([A-Za-z_][\w-]*)\s*>([\s\S]*?)</\s*\1\s*>",
    re.IGNORECASE,
)
# Forward-only delimiters for the lazy XML patterns above, so untrusted "many
# openers, no closer" model output can't drive finditer's O(n^2) lazy rescan
# (CodeQL py/polynomial-redos). Consumed by _iter_xml_invoke / _iter_xml_direct.
_XML_INVOKE_OPEN_RE = re.compile(r'<invoke\s+name=["\'](\w+)["\']>\s*', re.IGNORECASE)
_XML_INVOKE_CLOSE_RE = re.compile(r'</invoke>', re.IGNORECASE)
_XML_DIRECT_OPEN_RE = re.compile(r"<\s*([A-Za-z_][\w-]*)\s*>", re.IGNORECASE)
# Split <parameter ...>...</parameter> delimiters: the parameter scan inside an
# invoke body is forward-only too, so a closed invoke stuffed with unclosed
# parameter openers can't drive finditer's O(n^2) rescan. See _iter_named_blocks.
_XML_PARAM_OPEN_RE = re.compile(r'<parameter\s+name=["\'](\w+)["\']>', re.IGNORECASE)
_XML_PARAM_CLOSE_RE = re.compile(r'</parameter>', re.IGNORECASE)
# Closer tokens (any tag name) for the backref scanners, pre-indexed by name so a
# flood of distinct unclosed tag names stays near-linear. See _iter_backref_blocks.
_XML_DIRECT_CLOSE_ANY_RE = re.compile(r"</\s*([A-Za-z_][\w-]*)\s*>", re.IGNORECASE)
# `args => { ... }` opener (its closer is the last `}`, found with rfind) and the
# `<tag>` opener for tool_code XML params — both split out of greedy/backref
# patterns that finditer would otherwise rescan from every opener. See
# _parse_tool_call_block / _parse_tool_code_block.
_ARGS_BRACE_OPEN_RE = re.compile(r'args\s*(?:=>|:|=)\s*\{')
_TOOL_CODE_PARAM_OPEN_RE = re.compile(r"<(\w+)>")
_TOOL_CODE_PARAM_CLOSE_ANY_RE = re.compile(r"</(\w+)>")

# Pattern 3b: StepFun Step-3.x native tool-call tokens. The tokenizer defines:
#   <｜tool▁calls▁begin｜> ... <｜tool▁calls▁end｜>
#   <｜tool▁call▁begin｜>tool_name<｜tool▁sep｜>{...}<｜tool▁call▁end｜>
# These can leak as text through llama.cpp/Ollama-style endpoints when the
# engine does not return structured OpenAI tool_calls.
_STEPFUN_CALL_BEGIN = "<｜tool▁call▁begin｜>"
_STEPFUN_CALL_SEP = "<｜tool▁sep｜>"
_STEPFUN_CALL_END = "<｜tool▁call▁end｜>"
_STEPFUN_CALLS_BEGIN = "<｜tool▁calls▁begin｜>"
_STEPFUN_CALLS_END = "<｜tool▁calls▁end｜>"

# Pattern 4: <tool_code> blocks (MiniMax-M2.5 style)
# {tool => 'tool_name', args => '<param>value</param>'}
_TOOL_CODE_RE = re.compile(
    r"<tool_code>\s*\{([\s\S]*?)\}\s*</tool_code>",
    re.IGNORECASE,
)
# _TOOL_CODE_RE's delimiters, split for _iter_delimited's forward-only scan.
_TOOL_CODE_OPEN_RE = re.compile(r"<tool_code>\s*\{", re.IGNORECASE)
_TOOL_CODE_CLOSE_RE = re.compile(r"\}\s*</tool_code>", re.IGNORECASE)

# Pattern 4b: Gemma-style <|tool_call|> call:tool_name{args} <tool_call|>
# `B1902`. The two delimiters of the one lazy pattern this used to be,
# `<\|?tool_call\|?>\s*call:([\w\d_-]+)\s*(\{[\s\S]*?\})\s*<\|?tool_call\|?>`,
# scanned forward-only like the patterns above (`_iter_named_blocks`). That
# pattern rescanned to the end of the reply from every opener, so 4,000
# openers with no closer took 6 s to parse, on the server's event loop.
_GEMMA_TOOL_CALL_OPEN_RE = re.compile(
    r"<\|?tool_call\|?>\s*call:([\w\d_-]+)\s*\{",
    re.IGNORECASE,
)
_GEMMA_TOOL_CALL_CLOSE_RE = re.compile(
    r"\}\s*<\|?tool_call\|?>",
    re.IGNORECASE,
)

# Pattern 4c: Open-function wrapper emitted by some local MLX/Exo models.
# Example:
#   <function_model>
#   <function_call>web_search</function_call>
#   <parameters>{"query":"Sweden news today"}</parameters>
#   </function_model>
_FUNCTION_MODEL_OPEN_RE = re.compile(r"<function_model>\s*", re.IGNORECASE)
_FUNCTION_MODEL_CLOSE_RE = re.compile(r"</function_model>", re.IGNORECASE)
_FUNCTION_MODEL_NAME_RE = re.compile(
    r"<function_call>\s*([A-Za-z_][\w-]*)\s*</function_call>",
    re.IGNORECASE,
)
_FUNCTION_MODEL_PARAMS_OPEN_RE = re.compile(r"<parameters>\s*", re.IGNORECASE)
_FUNCTION_MODEL_PARAMS_CLOSE_RE = re.compile(r"</parameters>", re.IGNORECASE)
_QWEN_ROLE_MARKER_RE = re.compile(r"</?\|(?:assistant|assistan|user|system|tool)\|>?|</\|end\|>?", re.IGNORECASE)
# At least one pipe is required around `end`. Both pipes used to be optional
# (`\|?end\|?`), which also matched a bare `end` on its own line and deleted it
# from ordinary prose and from Ruby/Lua/shell snippets that close blocks with
# one; see #5547. `|end`, `end|`, `|end|` and `/|end|` still strip as before.
_QWEN_BARE_MARKER_RE = re.compile(
    r"(?:^|[\t\r\n ])(?:/?\|end\||\|end|end\|)(?=[\t\r\n ]|$)|"
    r"(?:^|[\r\n])[ \t]*assistan(?:t)?[ \t]*(?=[\r\n]|$)",
    re.IGNORECASE,
)


# Pattern 5: DeepSeek DSML markup leaking into content. When deepseek
# models can't emit structured tool_calls (e.g. we sent no tool schemas
# that round, or the API didn't parse them), they fall back to raw
# markup using fullwidth-pipe delimiters:
#   <｜｜DSML｜｜tool_calls>
#     <｜｜DSML｜｜invoke name="web_search">
#       <｜｜DSML｜｜parameter name="query" string="true">QUERY</｜｜DSML｜｜parameter>
#     </｜｜DSML｜｜invoke>
#   </｜｜DSML｜｜tool_calls>
# We normalize it into the standard <invoke>/<parameter> form so the
# existing XML parser + stripper handle it (parse → execute; strip →
# never show the garbage to the user). The pipe run is tolerant of
# fullwidth (U+FF5C) and ascii '|' in any count.
# `B1800`. The outer wrapper is `tool_calls` (V4), `function_calls`
# (V3.2) or the short `calls` hosted variants write; any other word left
# the two wrapper tags in the saved reply after the call inside had run.
_DSML_PIPES = r"[｜|]+"
def _normalize_dsml(text: str) -> str:
    if not isinstance(text, str):
        return ""
    if "DSML" not in text:
        return text
    t = text
    t = re.sub(rf"<\s*{_DSML_PIPES}\s*DSML\s*{_DSML_PIPES}\s*(?:tool_calls|function_calls|calls)\s*>", "<tool_call>", t, flags=re.IGNORECASE)
    t = re.sub(rf"<\s*/\s*{_DSML_PIPES}\s*DSML\s*{_DSML_PIPES}\s*(?:tool_calls|function_calls|calls)\s*>", "</tool_call>", t, flags=re.IGNORECASE)
    t = re.sub(rf"<\s*{_DSML_PIPES}\s*DSML\s*{_DSML_PIPES}\s*invoke\s+name=", "<invoke name=", t, flags=re.IGNORECASE)
    t = re.sub(rf"<\s*/\s*{_DSML_PIPES}\s*DSML\s*{_DSML_PIPES}\s*invoke\s*>", "</invoke>", t, flags=re.IGNORECASE)
    # parameter open tag — drop any extra attrs (e.g. string="true").
    t = re.sub(rf'<\s*{_DSML_PIPES}\s*DSML\s*{_DSML_PIPES}\s*parameter\s+name=(["\'][^"\']+["\'])[^>]*>',
               r"<parameter name=\1>", t, flags=re.IGNORECASE)
    t = re.sub(rf"<\s*/\s*{_DSML_PIPES}\s*DSML\s*{_DSML_PIPES}\s*parameter\s*>", "</parameter>", t, flags=re.IGNORECASE)
    return t

# `B1727`. Every model family's own tool-call text, read as one shape.
#
# The owner (2026-11-01): Qwen Coder 30B built a landing page "within a file
# structure and referenced its own files numerous times but those files could
# not be located", while Gemma made files fine — *"Ensure the Tools/MCP/Skills
# etc are LLM agnostic — so that ALL LLMs can use them."* Measured on this
# tree: Qwen3-Coder's native call — `<tool_call><function=write_file>
# <parameter=path>…</parameter>…</function></tool_call>` — parsed to nothing,
# and the stripper then removed it from the reply, so the call vanished: no
# file, no card, and the model went on as if it had written it. The same held
# for Llama 3's `<|python_tag|>` JSON, Mistral's `[TOOL_CALLS]`, GLM's
# `<arg_key>/<arg_value>`, gpt-oss's `to=functions.x … <|message|>`, Kimi's
# `<|tool_call_begin|>`, Granite's `<|tool_call|>`, Phi-4's `functools[…]` and
# a whole reply that is Llama's bare `{"name": …, "parameters": …}`.
#
# A local server (LM Studio, Ollama, llama.cpp) is meant to turn these into
# structured `tool_calls`, and when its template parser misses one the text
# reaches Pantheon as content. So each family is rewritten here into the
# Hermes form `<tool_call>{"name": …, "arguments": {…}}</tool_call>`, which
# `parse_tool_blocks` already executes and `strip_tool_blocks` already hides —
# one path, whatever the model (`Law 7`). Scans are literal `find` loops or
# anchored patterns, never an open-ended backtracking regex over the reply.

# Argument names whose value is text to pass on verbatim, never JSON to decode:
# a file whose content is `{"a": 1}` or `42` must be written as those
# characters.
_VERBATIM_ARG_KEYS = frozenset({
    "content", "code", "command", "text", "body", "query", "path", "file_path",
    "filename", "old_string", "new_string", "old_str", "new_str", "old_text",
    "new_text", "patch", "diff", "script", "message", "prompt", "url", "html",
    "markdown", "title", "description", "pattern", "replacement", "input",
    "queries", "search", "find", "replace",
})
_NUMBER_RE = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?")


def _coerce_markup_value(key: str, raw: str):
    """A parameter written as text inside markup, as the JSON value it means."""
    value = raw
    # Qwen3-Coder puts each value on its own lines; the newline after the tag
    # and the one before the close are layout, not content.
    if value.startswith("\r\n"):
        value = value[2:]
    elif value.startswith("\n"):
        value = value[1:]
    if value.endswith("\r\n"):
        value = value[:-2]
    elif value.endswith("\n"):
        value = value[:-1]
    if key.lower() in _VERBATIM_ARG_KEYS:
        return value
    t = value.strip()
    if t in ("true", "false", "null"):
        return json.loads(t)
    if _NUMBER_RE.fullmatch(t):
        return json.loads(t)
    if t[:1] in ("{", "["):
        try:
            return json.loads(t)
        except (ValueError, TypeError):
            return value
    return value


def _clean_call_name(name: str) -> str:
    """`functions.write_file:0` (gpt-oss, Kimi) → `write_file`."""
    n = (name or "").strip()
    if n.startswith("functions."):
        n = n[len("functions."):]
    if ":" in n and n.rsplit(":", 1)[1].isdigit():
        n = n.rsplit(":", 1)[0]
    return n.strip()


def _hermes_call(name: str, args) -> str:
    r"""One call in the Hermes wrapper the parser below already reads.

    `</` is written `<\/` — the same JSON — so a file's own `</tool_call>`
    text can never close the wrapper early."""
    payload = json.dumps({"name": _clean_call_name(name), "arguments": args if isinstance(args, dict) else {}})
    return "<tool_call>" + payload.replace("</", "<\\/") + "</tool_call>"


def _json_calls_from(value):
    """`[{"name", "arguments"|"parameters"}]` or one such object → [(name, args)]."""
    items = value if isinstance(value, list) else [value]
    calls = []
    for item in items:
        if not isinstance(item, dict):
            return []
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            fn = item.get("function")
            if isinstance(fn, dict) and isinstance(fn.get("name"), str):
                name, item = fn["name"], fn
            else:
                return []
        args = item.get("arguments", item.get("parameters", {}))
        if isinstance(args, str):
            try:
                args = json.loads(args) if args.strip() else {}
            except (ValueError, TypeError):
                return []
        if not isinstance(args, dict):
            return []
        calls.append((name, args))
    return calls


def _decode_json_before(text: str, j: int, stop: str):
    """`raw_decode` of the JSON at `text[j]`, read only up to the next `stop`.

    A failed `raw_decode` counts the newlines from the START of the string it
    was given to report a line number, so decoding in place over a reply full
    of markers was quadratic (measured: 20,000 `[TOOL_CALLS]a[ARGS]` took 3 s
    against 0.05 s before this parser). Each call reads only its own stretch,
    and the stretches never overlap."""
    bound = text.find(stop, j + 1) if stop else -1
    chunk = text[j:bound] if bound >= 0 else text[j:]
    value, end = json.JSONDecoder().raw_decode(chunk)
    return value, j + end


_QWEN_CODER_FUNC_RE = re.compile(r"<function=([A-Za-z_][\w.\-]{0,127})>")
_QWEN_CODER_PARAM_RE = re.compile(r"<parameter=([A-Za-z_][\w.\-]{0,127})>")


def _qwen_coder_params(body: str):
    """`<parameter=k>v</parameter>…` → dict, or None when the body is not that.

    Each tag is matched where it must start (after whitespace), never searched
    for, so a body that is not a call is rejected at its first character."""
    params = {}
    pos = 0
    while True:
        ws = pos
        while ws < len(body) and body[ws] in " \t\r\n":
            ws += 1
        m = _QWEN_CODER_PARAM_RE.match(body, ws)
        if not m:
            break
        close = body.find("</parameter>", m.end())
        if close < 0:
            # The model stopped on its stop token mid-value: the rest is the value.
            params[m.group(1)] = _coerce_markup_value(m.group(1), body[m.end():])
            pos = len(body)
            break
        params[m.group(1)] = _coerce_markup_value(m.group(1), body[m.end():close])
        pos = close + len("</parameter>")
    if body[pos:].strip():
        return None
    return params


def _normalize_qwen_coder(text: str) -> str:
    """Qwen3-Coder: `[<tool_call>] <function=NAME> <parameter=K>V</parameter>… </function> [</tool_call>]`."""
    if "<function=" not in text:
        return text
    out = []
    pos = 0
    close = -2  # -2: not looked for yet; -1: there is none after this point
    while True:
        m = _QWEN_CODER_FUNC_RE.search(text, pos)
        if not m:
            out.append(text[pos:])
            break
        # One forward scan for the closer, reused by every opener before it, so
        # a flood of openers stays linear (`test_redos_xml_tool_parsers`).
        if close == -2 or (close >= 0 and close < m.end()):
            close = text.find("</function>", m.end())
        body_end = close if close >= 0 else len(text)
        after = close + len("</function>") if close >= 0 else len(text)
        params = _qwen_coder_params(text[m.end():body_end])
        if params is None:
            out.append(text[pos:m.end()])
            pos = m.end()
            continue
        before = text[pos:m.start()]
        trimmed = before.rstrip()
        if trimmed.endswith("<tool_call>"):
            before = trimmed[:-len("<tool_call>")]
        rest = text[after:]
        lead = len(rest) - len(rest.lstrip())
        if rest.lstrip().startswith("</tool_call>"):
            after += lead + len("</tool_call>")
        out.append(before)
        out.append(_hermes_call(m.group(1), params))
        pos = after
    return "".join(out)


def _normalize_glm(text: str) -> str:
    """GLM-4.5/4.6: `<tool_call>NAME <arg_key>k</arg_key><arg_value>v</arg_value>… </tool_call>`."""
    if "<arg_key>" not in text:
        return text
    out = []
    pos = 0
    while True:
        start = text.find("<tool_call>", pos)
        if start < 0:
            out.append(text[pos:])
            break
        end = text.find("</tool_call>", start)
        if end < 0:
            out.append(text[pos:])
            break
        body = text[start + len("<tool_call>"):end]
        first = body.find("<arg_key>")
        if first < 0:
            out.append(text[pos:end + len("</tool_call>")])
            pos = end + len("</tool_call>")
            continue
        name = body[:first].strip()
        args = {}
        ok = bool(re.fullmatch(r"[A-Za-z_][\w.\-]{0,127}", name))
        i = first
        while ok and i < len(body):
            seg = body[i:]
            if not seg.strip():
                break
            seg_lead = len(seg) - len(seg.lstrip())
            i += seg_lead
            if not body.startswith("<arg_key>", i):
                ok = False
                break
            k_end = body.find("</arg_key>", i)
            v_start = body.find("<arg_value>", k_end if k_end >= 0 else i)
            v_end = body.find("</arg_value>", v_start if v_start >= 0 else i)
            if min(k_end, v_start, v_end) < 0 or body[k_end + len("</arg_key>"):v_start].strip():
                ok = False
                break
            key = body[i + len("<arg_key>"):k_end].strip()
            args[key] = _coerce_markup_value(key, body[v_start + len("<arg_value>"):v_end])
            i = v_end + len("</arg_value>")
        if not ok:
            out.append(text[pos:end + len("</tool_call>")])
            pos = end + len("</tool_call>")
            continue
        out.append(text[pos:start])
        out.append(_hermes_call(name, args))
        pos = end + len("</tool_call>")
    return "".join(out)


def _replace_marker_json(text: str, marker: str, closers=()) -> str:
    """`MARKER <json array or object>[closer]` → Hermes calls (Llama `<|python_tag|>`,
    Granite `<|tool_call|>`, Phi-4 `functools`, Mistral v3 `[TOOL_CALLS]`)."""
    if marker not in text:
        return text
    out = []
    pos = 0
    while True:
        start = text.find(marker, pos)
        if start < 0:
            out.append(text[pos:])
            break
        j = start + len(marker)
        while j < len(text) and text[j] in " \t\r\n":
            j += 1
        if j >= len(text) or text[j] not in "[{":
            out.append(text[pos:j])
            pos = j
            continue
        try:
            value, end = _decode_json_before(text, j, marker)
        except ValueError:
            out.append(text[pos:j])
            pos = j
            continue
        calls = _json_calls_from(value)
        if not calls:
            out.append(text[pos:end])
            pos = end
            continue
        # Llama 3.1 may chain several objects with `;` after one python_tag.
        while True:
            k = end
            while k < len(text) and text[k] in " \t\r\n":
                k += 1
            if k < len(text) and text[k] == ";":
                k += 1
                while k < len(text) and text[k] in " \t\r\n":
                    k += 1
                try:
                    more, more_end = _decode_json_before(text, k, marker)
                except ValueError:
                    break
                more_calls = _json_calls_from(more)
                if not more_calls:
                    break
                calls += more_calls
                end = more_end
            else:
                break
        k = end
        while k < len(text) and text[k] in " \t\r\n":
            k += 1
        for closer in closers:
            if text.startswith(closer, k):
                end = k + len(closer)
                break
        out.append(text[pos:start])
        out.append("".join(_hermes_call(n, a) for n, a in calls))
        pos = end
    return "".join(out)


_MISTRAL_V11_RE = re.compile(r"\[TOOL_CALLS\]\s*([A-Za-z_][\w.\-]{0,127})\s*(?:\[CALL_ID\]\s*[\w\-]{1,64}\s*)?\[ARGS\]")


def _normalize_mistral_v11(text: str) -> str:
    """Mistral (v11+): `[TOOL_CALLS]NAME[ARGS]{json}`, repeated per call."""
    if "[ARGS]" not in text:
        return text
    out = []
    pos = 0
    while True:
        m = _MISTRAL_V11_RE.search(text, pos)
        if not m:
            out.append(text[pos:])
            break
        j = m.end()
        while j < len(text) and text[j] in " \t\r\n":
            j += 1
        if j >= len(text) or text[j] != "{":
            out.append(text[pos:m.end()])
            pos = m.end()
            continue
        try:
            args, end = _decode_json_before(text, j, "[TOOL_CALLS]")
        except ValueError:
            out.append(text[pos:m.end()])
            pos = m.end()
            continue
        if not isinstance(args, dict):
            out.append(text[pos:end])
            pos = end
            continue
        out.append(text[pos:m.start()])
        out.append(_hermes_call(m.group(1), args))
        pos = end
    return "".join(out)


_GPT_OSS_TO_RE = re.compile(r"to=functions\.([A-Za-z_][\w.\-]{0,127})")


def _normalize_gpt_oss(text: str) -> str:
    """gpt-oss (Harmony): `<|channel|>commentary to=functions.NAME … <|message|>{json}<|call|>`."""
    if "to=functions." not in text or "<|message|>" not in text:
        return text
    out = []
    pos = 0
    msg_at = -2
    while True:
        m = _GPT_OSS_TO_RE.search(text, pos)
        if not m:
            out.append(text[pos:])
            break
        if msg_at == -2 or (msg_at >= 0 and msg_at < m.end()):
            msg_at = text.find("<|message|>", m.end())
        msg = msg_at
        if msg < 0 or "\n" in text[m.end():msg]:
            out.append(text[pos:m.end()])
            pos = m.end()
            continue
        j = msg + len("<|message|>")
        if j >= len(text) or text[j] != "{":
            out.append(text[pos:m.end()])
            pos = m.end()
            continue
        try:
            args, end = _decode_json_before(text, j, "to=functions.")
        except ValueError:
            out.append(text[pos:m.end()])
            pos = m.end()
            continue
        if not isinstance(args, dict):
            out.append(text[pos:end])
            pos = end
            continue
        if text.startswith("<|call|>", end):
            end += len("<|call|>")
        start = m.start()
        for opener in ("<|start|>", "<|channel|>"):
            o = text.rfind(opener, pos, m.start())
            if o >= 0 and "\n" not in text[o:m.start()]:
                start = min(start, o)
        out.append(text[pos:start])
        out.append(_hermes_call(m.group(1), args))
        pos = end
    return "".join(out)


def _normalize_kimi(text: str) -> str:
    """Kimi K2: `<|tool_call_begin|>functions.NAME:0<|tool_call_argument_begin|>{json}<|tool_call_end|>`."""
    if "<|tool_call_begin|>" not in text:
        return text
    out = []
    pos = 0
    while True:
        start = text.find("<|tool_call_begin|>", pos)
        if start < 0:
            out.append(text[pos:])
            break
        sep = text.find("<|tool_call_argument_begin|>", start)
        end = text.find("<|tool_call_end|>", sep if sep >= 0 else start)
        if sep < 0 or end < 0:
            out.append(text[pos:])
            break
        name = text[start + len("<|tool_call_begin|>"):sep]
        calls = []
        try:
            args = json.loads(text[sep + len("<|tool_call_argument_begin|>"):end] or "{}")
            if isinstance(args, dict):
                calls = [(name, args)]
        except ValueError:
            pass
        out.append(text[pos:start])
        out.append(_hermes_call(*calls[0]) if calls else text[start:end + len("<|tool_call_end|>")])
        pos = end + len("<|tool_call_end|>")
    joined = "".join(out)
    return joined.replace("<|tool_calls_section_begin|>", "").replace("<|tool_calls_section_end|>", "")


def _normalize_bare_json_reply(text: str) -> str:
    """Llama 3.2 and others: a reply that is NOTHING but `{"name": …, "parameters"|"arguments": …}`.

    Only the whole reply, and only for a name some tool answers to: a model
    showing JSON in an explanation is prose, and stays prose."""
    t = text.strip()
    if not (t.startswith("{") and t.endswith("}") and '"name"' in t):
        return text
    try:
        value = json.loads(t)
    except ValueError:
        return text
    if not isinstance(value, dict) or not ({"parameters", "arguments"} & set(value)):
        return text
    calls = _json_calls_from(value)
    if len(calls) != 1:
        return text
    from src.tool_schemas import dispatch_name_for
    name = _clean_call_name(calls[0][0])
    if not name.startswith("mcp__"):
        name = name.lower()
    if dispatch_name_for(_TOOL_NAME_MAP.get(name, name)) is None:
        return text
    return _hermes_call(name, calls[0][1])


def _normalize_foreign_tool_markup(text: str) -> str:
    """Every family above, then DeepSeek's DSML, into forms the parser reads."""
    if not isinstance(text, str):
        return ""
    t = _normalize_dsml(text)
    t = _normalize_qwen_coder(t)
    t = _normalize_glm(t)
    t = _normalize_mistral_v11(t)
    t = _replace_marker_json(t, "[TOOL_CALLS]")
    t = _replace_marker_json(t, "<|python_tag|>", closers=("<|eom_id|>", "<|eot_id|>"))
    t = _replace_marker_json(t, "<|tool_call|>", closers=("<|/tool_call|>",))
    t = _replace_marker_json(t, "functools")
    t = _normalize_gpt_oss(t)
    t = _normalize_kimi(t)
    t = _normalize_bare_json_reply(t)
    return t


# Map model tool names to our tool types
_TOOL_NAME_MAP = {
    "shell": "bash",
    "bash": "bash",
    "terminal": "bash",
    "command": "bash",
    "execute": "bash",
    "run": "bash",
    "python": "python",
    # No `"code": "python"`: `code` is the Code drive's own registered tool
    # (`src/code_drive.py`), and the alias sent every call of it, native or
    # JSON, to `python` with no source, so the model could never open a project.
    "search": "web_search",
    "web_search": "web_search",
    "websearch": "web_search",
    "google_search": "web_search",
    "google_search_retrieval": "web_search",
    "google_search_grounding": "web_search",
    "web_fetch": "web_fetch",
    "webfetch": "web_fetch",
    "fetch_url": "web_fetch",
    "fetch": "web_fetch",
    "read": "read_file",
    "read_file": "read_file",
    "cat": "read_file",
    "write": "write_file",
    "write_file": "write_file",
    "save": "write_file",
    "apply_patch": "apply_patch",
    "patch": "apply_patch",
    "todowrite": "todowrite",
    "todo_write": "todowrite",
    "todo_update": "todowrite",
    "document": "update_document",
    "update_document": "update_document",
    "create_document": "create_document",
    "edit": "edit_document",
    "edit_document": "edit_document",
    "search_chats": "search_chats",
    "search_conversations": "search_chats",
    "find_chat": "search_chats",
    # `B1621`.
    "read_chat": "read_chat",
    "read_session": "read_chat",
    "apollo": "apollo",
    "fleet": "fleet",
    "board": "board",       # `B2465`
    "collab": "collab",     # `B2572`
    "kanban": "board",
    "boards": "board",
    "chat_with_model": "chat_with_model",
    "ask_model": "chat_with_model",
    "chat_model": "chat_with_model",
    "create_session": "create_session",
    "new_session": "create_session",
    "list_sessions": "list_sessions",
    "send_to_session": "send_to_session",
    "message_session": "send_to_session",
    "pipeline": "pipeline",
    "chain": "pipeline",
    "manage_session": "manage_session",
    "session_control": "manage_session",
    "manage_memory": "manage_memory",
    "memory": "manage_memory",
    "manage_tasks": "manage_tasks",
    "tasks": "manage_tasks",
    "schedule": "manage_tasks",
    "list_models": "list_models",
    "models": "list_models",
    "available_models": "list_models",
    "ui_control": "ui_control",
    "ui": "ui_control",
    "control": "ui_control",
    "api_call": "api_call",
    "api": "api_call",
    "integration": "api_call",
    "ask_teacher": "ask_teacher",
    "teacher": "ask_teacher",
    "manage_skills": "manage_skills",
    "skills": "manage_skills",
    "skill": "manage_skills",
    "suggest_document": "suggest_document",
    "suggest": "suggest_document",
    "review_document": "suggest_document",
    "manage_endpoints": "manage_endpoints",
    "endpoints": "manage_endpoints",
    "manage_mcp": "manage_mcp",
    "mcp_servers": "manage_mcp",
    "manage_webhooks": "manage_webhooks",
    "webhooks": "manage_webhooks",
    "manage_tokens": "manage_tokens",
    "tokens": "manage_tokens",
    "manage_documents": "manage_documents",
    "documents": "manage_documents",
    "manage_research": "manage_research",
    "list_research": "manage_research",
    "read_research": "manage_research",
    "open_research": "manage_research",
    "delete_research": "manage_research",
    "manage_settings": "manage_settings",
    "settings": "manage_settings",
    "preferences": "manage_settings",
    "manage_notes": "manage_notes",
    "notes": "manage_notes",
    "todo": "manage_notes",
    "todos": "manage_notes",
    "manage_bg_jobs": "manage_bg_jobs",
    "bg_jobs": "manage_bg_jobs",
    "background_jobs": "manage_bg_jobs",
}

_MISFENCED_WEB_TOOL_NAMES = {
    "web_search": "web_search",
    "websearch": "web_search",
    "google_search": "web_search",
    "google_search_retrieval": "web_search",
    "google_search_grounding": "web_search",
    "web_fetch": "web_fetch",
    "webfetch": "web_fetch",
    "fetch_url": "web_fetch",
}

_RAW_WEB_JSON_TOOL_RE = re.compile(
    r"\b(?:web_search|websearch|google_search|google_search_retrieval|google_search_grounding)\b",
    re.IGNORECASE,
)
_RAW_WEB_JSON_ALLOWED_KEYS = {"query", "queries", "time_filter", "freshness", "max_pages"}

# Narrow rescue for models that ignore native tool calling and print the UI
# command as plain text. Keep this intentionally tiny: open-panel is a harmless
# frontend event, while broad plain-text parsing of shell/doc/email tools would
# be unsafe.
#
# `B1902`. It matches exactly what it always matched, and it is no longer run
# from every line. It was `^\s*(?:`{1,3})?\s*ui_control … (panel)\s*(?:`{1,3})?\s*$`
# under `(?im)`, searched over the whole reply: `^` tried every line start and
# the two `\s*` around the optional backticks split a run of blank lines every
# possible way, so a reply of 1,500 newlines took 13 s to parse and as long
# again to strip, on the server's event loop. Now the prefix is possessive
# (what follows each part can never be what it gave back), the tail tries the
# same alternatives in the same order without nesting two `\s*`, and
# `_iter_plain_ui_open_panel` tries it once per `ui_control` in the text.
_PLAIN_UI_OPEN_PANEL_RE = re.compile(
    r"(?im)^\s*+(?:`{1,3})?+\s*+ui_control\s+open_panel\s+"
    r"(documents?|library|gallery|images?|email|inbox|mail|sessions?|chats?|history|"
    r"notes?|brain|memor(?:y|ies)|skills?|settings|preferences|cookbook|models?)"
    r"(?:\s*+(?:\Z|`{1,3}+(?!`)(?:\s*+\Z|\s*(?=\n)))|\s*(?=\n))"
)
_PLAIN_UI_CANDIDATE_RE = re.compile(r"ui_control", re.IGNORECASE)


def _plain_ui_match_start(text: str, floor: int, cand: int) -> int:
    """The leftmost line start in ``[floor, cand]`` from which the rescue's
    prefix (whitespace, at most one run of 1-3 backticks, whitespace) reaches
    the ``ui_control`` at ``cand``, or -1 when none does. Walks back from it,
    never past ``floor`` (the end of the previous match), as ``re.finditer``
    never looks behind where its last match ended."""
    a = cand
    while a > floor and text[a - 1].isspace():
        a -= 1
    b, n = a, 0
    while b > floor and n < 3 and text[b - 1] == "`":
        b -= 1
        n += 1
    if n and not (b > floor and text[b - 1] == "`"):
        m = b
        while m > floor and text[m - 1].isspace():
            m -= 1
    else:
        m = a
    if m == 0 or text[m - 1] == "\n":
        return m
    nl = text.find("\n", m, cand)
    return nl + 1 if nl >= 0 else -1


def _iter_plain_ui_open_panel(text: str):
    """``_PLAIN_UI_OPEN_PANEL_RE.finditer(text)``, tried only where the literal
    ``ui_control`` occurs (`B1902`). Every line start that reaches one
    ``ui_control`` shares what follows it, so the leftmost is the only one
    worth trying; when it fails, the scan moves past that line."""
    pos = 0
    while (cand := _PLAIN_UI_CANDIDATE_RE.search(text, pos)) is not None:
        start = _plain_ui_match_start(text, pos, cand.start())
        match = _PLAIN_UI_OPEN_PANEL_RE.match(text, start) if start >= 0 else None
        if match is not None:
            yield match
            pos = match.end()
            continue
        nl = text.find("\n", cand.end())
        pos = len(text) if nl < 0 else nl + 1


def _strip_plain_ui_open_panel(text: str) -> str:
    """``_PLAIN_UI_OPEN_PANEL_RE.sub("", text)`` over ``_iter_plain_ui_open_panel``."""
    out, pos = [], 0
    for match in _iter_plain_ui_open_panel(text):
        out.append(text[pos:match.start()])
        pos = match.end()
    if not out:
        return text
    out.append(text[pos:])
    return "".join(out)


# ---------------------------------------------------------------------------
# Parsing functions
# ---------------------------------------------------------------------------

def _literal_string(value) -> Optional[str]:
    """Return a string from a small literal AST node, or None."""
    try:
        parsed = ast.literal_eval(value)
    except (ValueError, SyntaxError, TypeError):
        return None
    if isinstance(parsed, str):
        return parsed.strip()
    if isinstance(parsed, list):
        for item in parsed:
            if isinstance(item, str) and item.strip():
                return item.strip()
    return None


def _parse_misfenced_web_lookup(content: str) -> Optional[ToolBlock]:
    """Recover simple web_search/web_fetch calls wrapped in python/bash fences.

    Some local fenced-tool models write:

        ```python
        web_search("latest python release")
        ```

    That is an intended tool call, not Python code. Keep this intentionally
    narrow: only a single bare function call to a known web tool alias converts.
    """
    try:
        module = ast.parse(content.strip(), mode="exec")
    except SyntaxError:
        return None
    if len(module.body) != 1 or not isinstance(module.body[0], ast.Expr):
        return None
    call = module.body[0].value
    if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name):
        return None

    mapped = _MISFENCED_WEB_TOOL_NAMES.get(call.func.id.lower())
    if mapped not in ("web_search", "web_fetch"):
        return None
    if len(call.args) > 1:
        return None

    args = {}
    if call.args:
        key = "url" if mapped == "web_fetch" else "query"
        value = _literal_string(call.args[0])
        if not value:
            return None
        args[key] = value

    allowed = {"query", "queries", "url", "time_filter", "freshness", "max_pages"}
    for keyword in call.keywords:
        if keyword.arg not in allowed:
            return None
        key = "query" if keyword.arg == "queries" else keyword.arg
        value = _literal_string(keyword.value)
        if value is not None:
            args[key] = value
            continue
        try:
            parsed = ast.literal_eval(keyword.value)
        except (ValueError, SyntaxError, TypeError):
            return None
        if key == "max_pages" and isinstance(parsed, int):
            args[key] = parsed
            continue
        return None

    if mapped == "web_search":
        query = args.get("query")
        if not query:
            return None
        payload = {"query": query}
        for key in ("time_filter", "freshness", "max_pages"):
            if key in args:
                payload[key] = args[key]
        if len(payload) == 1:
            return ToolBlock("web_search", query)
        return ToolBlock("web_search", json.dumps(payload))

    url = args.get("url")
    if not url:
        return None
    return ToolBlock("web_fetch", url)



def _parse_misfenced_read_file_lookup(content: str, *, allow_shell_style: bool = False) -> Optional[ToolBlock]:
    """Recover simple read_file calls wrapped in python/bash fences."""
    stripped = content.strip()
    if not stripped:
        return None

    try:
        module = ast.parse(stripped, mode="exec")
    except SyntaxError:
        module = None
    if module and len(module.body) == 1 and isinstance(module.body[0], ast.Expr):
        call = module.body[0].value
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Name):
            if call.func.id.lower() != "read_file" or len(call.args) > 1:
                return None
            args = {}
            if call.args:
                path = _literal_string(call.args[0])
                if not path:
                    return None
                args["path"] = path
            allowed = {"path", "file", "file_path", "offset", "limit"}
            for keyword in call.keywords:
                if keyword.arg not in allowed:
                    return None
                key = "path" if keyword.arg in ("file", "file_path") else keyword.arg
                if key == "path":
                    path = _literal_string(keyword.value)
                    if not path:
                        return None
                    args["path"] = path
                    continue
                try:
                    value = ast.literal_eval(keyword.value)
                except (ValueError, SyntaxError, TypeError):
                    return None
                if not isinstance(value, int) or value < 0:
                    return None
                args[key] = value
            if not args.get("path"):
                return None
            from src.tool_schemas import function_call_to_tool_block
            return function_call_to_tool_block("read_file", json.dumps(args))

    if not allow_shell_style:
        return None
    lines = [line.strip() for line in stripped.splitlines() if line.strip()]
    if len(lines) != 1:
        return None
    match = re.fullmatch(r"read_file\s+(.+)", lines[0], re.IGNORECASE)
    if not match:
        return None
    path = match.group(1).strip()
    if not path:
        return None
    if path.startswith("{"):
        try:
            args = json.loads(path)
        except json.JSONDecodeError:
            return None
        if not isinstance(args, dict):
            return None
        normalized = {}
        raw_path = args.get("path") or args.get("file") or args.get("file_path")
        if isinstance(raw_path, str) and raw_path.strip():
            normalized["path"] = raw_path.strip()
        for key in ("offset", "limit"):
            value = args.get(key)
            if isinstance(value, int) and value >= 0:
                normalized[key] = value
        if not normalized.get("path"):
            return None
        from src.tool_schemas import function_call_to_tool_block
        return function_call_to_tool_block("read_file", json.dumps(normalized))
    if len(path) >= 2 and path[0] == path[-1] and path[0] in "'\"":
        path = path[1:-1].strip()
    if not path:
        return None
    return ToolBlock("read_file", path)


def _coerce_raw_web_query(value) -> Optional[str]:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, list):
        for item in value:
            if isinstance(item, str) and item.strip():
                return item.strip()
    return None


def _raw_web_json_to_tool_block(payload) -> Optional[ToolBlock]:
    if not isinstance(payload, dict):
        return None
    if set(payload) - _RAW_WEB_JSON_ALLOWED_KEYS:
        return None

    query = _coerce_raw_web_query(payload.get("query"))
    if not query:
        query = _coerce_raw_web_query(payload.get("queries"))
    if not query:
        return None

    content = {"query": query}
    for key in ("time_filter", "freshness"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip().lower() in ("day", "week", "month", "year"):
            content[key] = value.strip().lower()

    max_pages = payload.get("max_pages")
    if isinstance(max_pages, int) and 1 <= max_pages <= 10:
        content["max_pages"] = max_pages

    if len(content) == 1:
        return ToolBlock("web_search", query)
    return ToolBlock("web_search", json.dumps(content))


def _parse_raw_web_json_lookup(text: str) -> Optional[tuple[ToolBlock, tuple[int, int]]]:
    """Recover local text-model web_search calls emitted as prose + bare JSON.

    Some non-native tool models leak the intended call as:

        Need to do web_search for ...
        {"query": "...", "time_filter": "week"}

    Keep this narrower than fenced/tool markup: it only runs when a known web
    tool name appears shortly before a JSON object shaped like web_search args.
    """
    if not isinstance(text, str):
        return None

    decoder = json.JSONDecoder()
    for mention in _RAW_WEB_JSON_TOOL_RE.finditer(text):
        search_start = mention.end()
        search_end = min(len(text), search_start + 1200)
        for brace in re.finditer(r"\{", text[search_start:search_end]):
            start = search_start + brace.start()
            try:
                parsed, end = decoder.raw_decode(text[start:])
            except json.JSONDecodeError:
                continue
            block = _raw_web_json_to_tool_block(parsed)
            if block:
                return block, (start, start + end)
    return None


def _looks_like_openai_tool_call_blob(value) -> bool:
    """Return True for raw OpenAI-style tool-call JSON leaked as text."""
    if isinstance(value, list):
        return bool(value) and all(_looks_like_openai_tool_call_blob(item) for item in value)
    if not isinstance(value, dict):
        return False
    fn = value.get("function")
    if isinstance(fn, dict) and isinstance(fn.get("name"), str):
        return True
    return False


def _raw_openai_tool_call_to_block(value) -> Optional[ToolBlock]:
    if isinstance(value, list):
        for item in value:
            block = _raw_openai_tool_call_to_block(item)
            if block:
                return block
        return None
    if not isinstance(value, dict):
        return None
    fn = value.get("function")
    if not isinstance(fn, dict):
        return None
    name = str(fn.get("name") or "").strip()
    if not name:
        return None
    tool_type = _TOOL_NAME_MAP.get(name, name)
    raw_args = fn.get("arguments") or {}
    try:
        args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
    except (json.JSONDecodeError, TypeError):
        args = {}
    if not isinstance(args, dict):
        args = {}
    # Common local-model typo seen in raw OpenAI JSON leaks.
    if "text" not in args and "tex" in args:
        args["text"] = args.get("tex")

    if tool_type.startswith("mcp__"):
        return ToolBlock(tool_type, json.dumps(args) if args else "{}")
    if name in BUILTIN_EMAIL_TOOLS:
        return ToolBlock(f"mcp__email__{name}", json.dumps(args) if args else "{}")
    if tool_type not in TOOL_TAGS:
        return None

    if tool_type == "bash":
        content = args.get("command", "")
    elif tool_type == "python":
        content = args.get("code", "")
    elif tool_type == "web_search":
        content = args.get("query", "")
        queries = args.get("queries")
        if not content and isinstance(queries, list) and queries:
            content = str(queries[0])
        elif not content and queries:
            content = str(queries)
        tf = args.get("time_filter")
        if content and isinstance(tf, str) and tf in ("day", "week", "month", "year"):
            content = json.dumps({"query": content, "time_filter": tf})
    elif tool_type == "web_fetch":
        content = args.get("url") or args.get("domain") or ""
    elif tool_type == "read_file":
        content = json.dumps(args) if (args.get("offset") or args.get("limit")) else args.get("path", "")
    elif tool_type in ("grep", "glob", "ls", "edit_file"):
        content = json.dumps(args) if args else "{}"
    elif tool_type == "write_file":
        # `B1672`: the native call's own conversion, so an append is kept.
        from src.agent_tools.filesystem_tools import write_file_content
        content = write_file_content(args)
    elif tool_type == "create_document":
        # `B2026`: the native call's own conversion, so the language is one
        # the editor has or none.
        from src.agent_tools.document_tools import create_document_text
        content = create_document_text(args)
    elif tool_type == "update_document":
        content = args.get("content", "")
    elif tool_type in ("edit_document", "suggest_document"):
        marker = "SUGGEST" if tool_type == "suggest_document" else "REPLACE"
        blocks = []
        for edit in args.get("suggestions" if tool_type == "suggest_document" else "edits", []) or []:
            if not isinstance(edit, dict):
                continue
            block = f'<<<FIND>>>\n{edit.get("find", "")}\n<<<{marker}>>>\n{edit.get("replace", "")}'
            if tool_type == "suggest_document":
                block += f'\n<<<REASON>>>\n{edit.get("reason", "")}'
            blocks.append(block + "\n<<<END>>>")
        content = "\n".join(blocks)
    elif tool_type == "search_chats":
        content = args.get("query", "")
    elif tool_type == "read_chat":
        content = json.dumps(args)      # `B1621`
    elif tool_type == "apollo":
        content = json.dumps(args)
    elif tool_type == "fleet":
        content = json.dumps(args)
    elif tool_type == "collab":
        content = json.dumps(args)      # `B2572`
    elif tool_type == "board":
        content = json.dumps(args)      # `B2465`
    elif tool_type == "chat_with_model":
        content = args.get("model", "") + "\n" + args.get("message", "")
    elif tool_type == "create_session":
        content = args.get("name", "Untitled") + "\n" + args.get("model", "")
    elif tool_type == "list_sessions":
        content = args.get("filter", "")
    elif tool_type == "send_to_session":
        content = args.get("session_id", "") + "\n" + args.get("message", "")
    elif tool_type == "pipeline":
        content = json.dumps({"steps": args.get("steps", [])})
    elif tool_type == "manage_session":
        action = args.get("action", "")
        if action == "list":
            keyword = args.get("keyword", "") or args.get("value", "")
            content = "list" + (("\n" + keyword) if keyword and keyword.lower() != "current" else "")
        else:
            content = action + "\n" + args.get("session_id", "current")
            if args.get("value"):
                content += "\n" + args["value"]
    elif tool_type == "manage_memory":
        action = args.get("action", "")
        if action == "add":
            content = "add\n" + str(args.get("text", ""))
            if args.get("category"):
                content += "\n" + str(args["category"])
        elif action == "edit":
            content = "edit\n" + str(args.get("memory_id", "")) + "\n" + str(args.get("text", ""))
        elif action == "delete":
            content = "delete\n" + str(args.get("memory_id", ""))
        elif action == "search":
            content = "search\n" + str(args.get("text", ""))
        elif action == "list":
            content = "list" + (("\n" + str(args["category"])) if args.get("category") else "")
        else:
            content = action
    elif tool_type == "ui_control":
        action = args.get("action", "")
        name_arg = args.get("name", "")
        value = args.get("value", "")
        if action == "open_panel":
            content = f"open_panel {name_arg or value}"
            # `B1878`: the Workbench opens on one workflow when `value` names it.
            from src.ui_switches import WORKBENCH_PANEL_NAMES
            if name_arg and value and str(name_arg).strip().lower() in WORKBENCH_PANEL_NAMES:
                content += f" {value}"
        elif action == "toggle":
            content = f"toggle {name_arg} {value}"
        elif action == "show":
            from src.apollo.orb import show_content
            content = show_content(args)
        else:
            content = action
    elif tool_type in ("manage_tasks", "manage_skills", "api_call", "manage_endpoints",
                       "manage_mcp", "manage_webhooks", "manage_tokens",
                       "manage_documents", "manage_settings", "manage_notes",
                       "manage_research", "manage_bg_jobs"):
        content = json.dumps(args)
    elif tool_type in ("get_workspace", "list_models"):
        content = args.get("filter", "") if tool_type == "list_models" else ""
    else:
        content = json.dumps(args) if args else ""
    return ToolBlock(tool_type, str(content or ""))


def _parse_raw_openai_tool_call_json(text: str) -> Optional[ToolBlock]:
    if not isinstance(text, str) or '"function"' not in text:
        return None
    decoder = json.JSONDecoder()
    for match in re.finditer(r"[\[{]", text):
        try:
            parsed, _end = decoder.raw_decode(text[match.start():])
        except json.JSONDecodeError:
            continue
        block = _raw_openai_tool_call_to_block(parsed)
        if block:
            return block
    return None


def _strip_raw_openai_tool_call_json(text: str) -> str:
    """Strip raw JSON tool calls such as {"function": {...}, "type": "function"}.

    Some local models emit native tool-call JSON into assistant text. The agent
    can still parse/execute it through the native path, but the raw payload must
    not render or persist as prose.
    """
    if not isinstance(text, str) or '"function"' not in text:
        return text
    decoder = json.JSONDecoder()
    pieces = []
    pos = 0
    changed = False
    for match in re.finditer(r"[\[{]", text):
        start = match.start()
        if start < pos:
            continue
        try:
            parsed, rel_end = decoder.raw_decode(text[start:])
        except json.JSONDecodeError:
            continue
        end = start + rel_end
        if not _looks_like_openai_tool_call_blob(parsed):
            continue
        pieces.append(text[pos:start])
        pos = end
        changed = True
        # Common broken local-model suffix: a standalone ] before a role marker.
        while pos < len(text) and text[pos] in " \t\r\n":
            pos += 1
        if pos < len(text) and text[pos] == "]":
            pos += 1
    if not changed:
        return text
    pieces.append(text[pos:])
    return "".join(pieces)

def _parse_tool_call_block(raw: str) -> Optional[ToolBlock]:
    """Parse a [TOOL_CALL] block into a ToolBlock.

    Handles formats like:
      {tool => "shell", args => {--command "ls -la"}}
      {tool: "shell", command: "ls -la"}
    """
    # Try to extract tool name
    tool_match = re.search(r'tool\s*(?:=>|:|=)\s*["\']?(\w+)["\']?', raw, re.IGNORECASE)
    if not tool_match:
        return None

    tool_name = tool_match.group(1).lower()
    # Fall back to the raw name when it's a real tool but not in the alias
    # map, so known tools (e.g. manage_calendar) aren't silently dropped.
    mapped = _TOOL_NAME_MAP.get(tool_name) or (tool_name if tool_name in TOOL_TAGS else None)
    if not mapped:
        return None

    # Extract the command/content — try several patterns
    content = None

    # Pattern: --command "value" or --command 'value'. The value runs to the
    # same unescaped quote that opened it: a lazy match to the first quote of
    # either kind cut `rm -rf ./dist/'old build'` to `rm -rf ./dist/` and ran
    # that.
    cmd_match = _COMMAND_FLAG_RE.search(raw)
    if cmd_match:
        content = _unquote(cmd_match)

    # Pattern: command => "value" or command: "value"
    if not content:
        cmd_match = _COMMAND_KEY_RE.search(raw)
        if cmd_match:
            content = _unquote(cmd_match)

    # Pattern: args => {content} — extract everything inside the nested braces.
    # Find the opener, then take through the LAST `}` (rfind). Equivalent to the
    # greedy `\{([\s\S]*)\}` capture, but the bounded opener + rfind avoids
    # finditer rescanning from every `args:{` opener (CodeQL py/polynomial-redos).
    if not content:
        am = _ARGS_BRACE_OPEN_RE.search(raw)
        close = raw.rfind('}')
        if am and close >= am.end():
            inner = raw[am.end():close].strip()
            # Strip quotes and key prefixes
            inner = re.sub(r'^--?\w+\s+', '', inner)
            inner = inner.strip('\'"')
            if inner:
                content = inner

    # Pattern: query/path/code => "value"
    if not content:
        for key in ("query", "path", "code", "content", "text", "file"):
            m = re.search(rf'{key}\s*(?:=>|:|=)\s*["\'](.+?)["\']', raw, re.DOTALL)
            if m:
                content = m.group(1)
                break

    # Last resort: take everything after the tool declaration
    if not content:
        rest = raw[tool_match.end():].strip()
        rest = re.sub(r'^[,;]\s*', '', rest)
        rest = rest.strip('{} \t\n\'"')
        if rest:
            content = rest

    if content:
        return ToolBlock(mapped, content.strip())
    return None


def _parse_xml_invoke(name, body) -> Optional[ToolBlock]:
    """Parse an <invoke name="tool"><parameter ...>...</parameter></invoke> call.

    Delegates content-shaping to function_call_to_tool_block — the SAME
    converter used for native function calls — so the full tool set (every
    name in TOOL_TAGS, plus email + MCP tools) and the correct per-tool
    content format are handled in ONE place. The previous version duplicated
    a partial, hand-maintained tool-name map plus a `key: value` serializer:
    any tool missing from that map (e.g. `manage_calendar`) was silently
    dropped, and JSON-arg tools got an unparseable `k: v` blob. Both bugs
    made deepseek's DSML `create_event` calls vanish with no execution.
    """
    # Lowercase the tool name: models often emit capitalized invoke names
    # (e.g. <invoke name="Bash">) and function_call_to_tool_block matches
    # case-sensitively against the lowercase _TOOL_NAME_MAP / TOOL_TAGS, so a
    # raw capitalized name would be silently dropped.
    # An `mcp__server__tool` name keeps its case: MCP tool names are
    # case-sensitive (`getJiraIssue`), and the plan/step denylists hold them as
    # written.
    tool_name = name if name.startswith("mcp__") else name.lower()
    params = {}
    for pname, pval in _iter_named_blocks(body, _XML_PARAM_OPEN_RE, _XML_PARAM_CLOSE_RE):
        params[pname] = pval.strip()
    # Local import to avoid a circular import at module load.
    from src.tool_schemas import function_call_to_tool_block
    return function_call_to_tool_block(tool_name, json.dumps(params))


def _parse_xml_direct_tool(name, body) -> Optional[ToolBlock]:
    """Parse direct XML tool tags inside <tool_call>.

    Some local models emit:
      <tool_call><web_search>query</web_search></tool_call>
    instead of the invoke/parameter shape:
      <tool_call><invoke name="web_search"><parameter name="query">query</parameter></invoke></tool_call>
    Keep this as an adapter to the canonical function-call converter so aliases
    and per-tool argument formatting stay in one place.
    """
    tool_name = name.lower().replace("-", "_")
    if tool_name in {"invoke", "parameter", "tool_call", "function_call"}:
        return None
    mapped = _TOOL_NAME_MAP.get(tool_name) or (tool_name if tool_name in TOOL_TAGS else None)
    if not mapped:
        return None
    body = body.strip()
    if not body:
        return None
    try:
        params = json.loads(body)
        if not isinstance(params, dict):
            params = {}
    except json.JSONDecodeError:
        if mapped == "web_search":
            params = {"query": body}
        elif mapped == "web_fetch":
            params = {"url": body}
        elif mapped == "bash":
            params = {"command": body}
        elif mapped == "python":
            params = {"code": body}
        elif mapped in ("read_file", "write_file"):
            params = {"path": body}
        else:
            params = {"content": body}
    from src.tool_schemas import function_call_to_tool_block
    return function_call_to_tool_block(mapped, json.dumps(params))


def _looks_like_json_body(body: str) -> bool:
    """True when a <tool_call> wrapper body is JSON, not XML markup."""
    return body.lstrip()[:1] in ("{", "[")


def _parse_json_tool_call_body(body: str) -> Optional[ToolBlock]:
    """Parse a Qwen/Hermes text-mode wrapper body: bare JSON inside <tool_call>.

      <tool_call>
      {"name": "bash", "arguments": {"command": "mkdir -p agent-test"}}
      </tool_call>

    Strict by design (issue #5187 / tracker #5333): the body must decode to an
    object with a string "name", and "arguments" — when present — must itself
    be an object. Anything else returns None rather than being coerced, so a
    malformed call is dropped instead of dispatching with mangled arguments.
    raw_decode tolerates trailing chatter after the JSON object; the trailing
    text is never scanned for tool markup. Conversion goes through
    function_call_to_tool_block so aliases and per-tool argument formatting
    stay identical to the XML invoke path.
    """
    stripped = body.strip()
    if not stripped.startswith("{"):
        return None
    try:
        parsed, _end = json.JSONDecoder().raw_decode(stripped)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    name = parsed.get("name")
    if not isinstance(name, str) or not name.strip():
        return None
    if "arguments" not in parsed and isinstance(parsed.get("parameters"), dict):
        # Llama 3's key for the same thing.
        parsed["arguments"] = parsed["parameters"]
    if "arguments" in parsed and not isinstance(parsed["arguments"], dict):
        return None
    args = parsed.get("arguments", {})
    from src.tool_schemas import function_call_to_tool_block
    name = name.strip()
    return function_call_to_tool_block(name if name.startswith("mcp__") else name.lower(),
                                       json.dumps(args))


def _iter_stepfun_tool_calls(text: str):
    """Yield StepFun native tool-call token bodies without regex backtracking."""
    pos = 0
    while True:
        start = text.find(_STEPFUN_CALL_BEGIN, pos)
        if start < 0:
            return
        name_start = start + len(_STEPFUN_CALL_BEGIN)
        sep = text.find(_STEPFUN_CALL_SEP, name_start)
        if sep < 0:
            return
        end = text.find(_STEPFUN_CALL_END, sep + len(_STEPFUN_CALL_SEP))
        if end < 0:
            return
        raw_name = text[name_start:sep].strip()
        body = text[sep + len(_STEPFUN_CALL_SEP):end].strip()
        if raw_name.lower() == "function" and body:
            # DeepSeek V3/R1: `function<sep>NAME\n```json\n{…}\n````. `B1727`.
            raw_name, _, body = body.partition("\n")
            raw_name, body = raw_name.strip(), body.strip()
            if body.startswith("```"):
                body = body.split("\n", 1)[1] if "\n" in body else ""
                if body.rstrip().endswith("```"):
                    body = body.rstrip()[:-3]
                body = body.strip()
        if raw_name and len(raw_name) <= 128:
            yield raw_name, body
        pos = end + len(_STEPFUN_CALL_END)


def _strip_stepfun_tool_markup(text: str) -> str:
    """Remove StepFun tool-call token blocks and wrappers using literal scans."""
    out = []
    pos = 0
    while True:
        start = text.find(_STEPFUN_CALL_BEGIN, pos)
        if start < 0:
            out.append(text[pos:])
            break
        end = text.find(_STEPFUN_CALL_END, start + len(_STEPFUN_CALL_BEGIN))
        if end < 0:
            out.append(text[pos:])
            break
        out.append(text[pos:start])
        pos = end + len(_STEPFUN_CALL_END)
    cleaned = "".join(out)
    return cleaned.replace(_STEPFUN_CALLS_BEGIN, "").replace(_STEPFUN_CALLS_END, "")


def _strip_bare_invoke_markup(text: str) -> str:
    """Remove bare <invoke ...>...</invoke> blocks without regex backtracking."""
    out = []
    pos = 0
    while True:
        start = text.lower().find("<invoke", pos)
        if start < 0:
            out.append(text[pos:])
            break
        tag_end = text.find(">", start)
        if tag_end < 0:
            out.append(text[pos:])
            break
        close = text.lower().find("</invoke>", tag_end + 1)
        if close < 0:
            out.append(text[pos:])
            break
        out.append(text[pos:start])
        pos = close + len("</invoke>")
    return "".join(out)


def _parse_stepfun_tool_call(tool_name: str, body: str) -> Optional[ToolBlock]:
    """Parse StepFun native tool-call tokens into an Pantheon ToolBlock."""
    tool_name = tool_name.lower().replace("-", "_").replace(".", "_")
    mapped = _TOOL_NAME_MAP.get(tool_name) or (tool_name if tool_name in TOOL_TAGS else None)
    if not mapped:
        return None
    body = (body or "").strip()
    if not body:
        return None
    try:
        params = json.loads(body)
        if not isinstance(params, dict):
            params = {}
    except json.JSONDecodeError:
        if mapped == "web_search":
            params = {"query": body}
        elif mapped == "web_fetch":
            params = {"url": body}
        elif mapped == "bash":
            params = {"command": body}
        elif mapped == "python":
            params = {"code": body}
        elif mapped in ("read_file", "write_file"):
            params = {"path": body}
        else:
            params = {"content": body}
    from src.tool_schemas import function_call_to_tool_block
    return function_call_to_tool_block(mapped, json.dumps(params))


def _parse_tool_code_block(raw: str) -> Optional[ToolBlock]:
    """Parse a <tool_code>{tool => 'name', args => '...'}</tool_code> block (MiniMax style)."""
    # Extract tool name
    tool_match = re.search(r"tool\s*=>\s*['\"](\S+?)['\"]", raw)
    if not tool_match:
        return None
    tool_name = tool_match.group(1).lower().replace('-', '_')
    # Strip MCP prefixes like "mcp__server__" or "cli-mcp-server-"
    for prefix in ("mcp__", "cli_mcp_server_", "desktop_commander_", "mcp_code_executor_"):
        if tool_name.startswith(prefix):
            tool_name = tool_name[len(prefix):]
            break

    mapped = _TOOL_NAME_MAP.get(tool_name)

    # Extract args content
    args_match = re.search(r"args\s*=>\s*['\"]?\s*([\s\S]*?)\s*['\"]?\s*$", raw, re.DOTALL)
    args_body = args_match.group(1).strip().strip("'\"") if args_match else ""

    # Parse XML params inside args (e.g. <command>ls</command>). Forward-only
    # backref scan so a `<x><x>...` opener flood can't drive the O(n^2) lazy
    # rescan (CodeQL py/polynomial-redos); see _iter_backref_blocks.
    xml_params = {}
    for pname, pval in _iter_backref_blocks(args_body, _TOOL_CODE_PARAM_OPEN_RE, _TOOL_CODE_PARAM_CLOSE_ANY_RE):
        xml_params[pname] = pval.strip()

    # When the model gave structured params, hand them to the canonical
    # converter (same as native calls + <invoke>) so the full tool set and
    # correct per-tool content format apply — not a partial map + k:v blob.
    if xml_params:
        from src.tool_schemas import function_call_to_tool_block
        block = function_call_to_tool_block(mapped or tool_name, json.dumps(xml_params))
        if block:
            return block

    # No structured params: args_body is a raw single value (e.g. a bash
    # command). Keep the freeform special-casing for the simple tools.
    if mapped:
        if mapped == "bash":
            content = xml_params.get("command", args_body)
        elif mapped == "python":
            content = xml_params.get("code", args_body)
        elif mapped == "web_search":
            content = xml_params.get("query", args_body)
        elif mapped == "web_fetch":
            content = xml_params.get("url", args_body)
        elif mapped in ("read_file", "write_file"):
            content = xml_params.get("path", xml_params.get("file_path", args_body))
        else:
            content = "\n".join(f"{k}: {v}" for k, v in xml_params.items()) if xml_params else args_body
        if content:
            return ToolBlock(mapped, content.strip())
    elif tool_name and args_body:
        # Unknown tool — try as MCP tool call
        content = "\n".join(f"{k}: {v}" for k, v in xml_params.items()) if xml_params else args_body
        return ToolBlock(tool_name, content.strip())
    return None


# `B1904`. The k:v fallback a Gemma call's body falls back to when neither JSON
# reading works was `(\w+)\s*:\s*["']?(.*?)["']?(?=\s*,\s*\w+\s*:|\s*\})`, and
# `re.finditer` retried it from every word character. Measured on `62c93ba2`:
# 20 KB of hex took 9.8 s and a value holding 40 KB of spaces 4.1 s, both
# quadratic, on the server's event loop. Upstream Odysseus ee48c9c5's one
# pass, verbatim: the same (key, value) pairs, in the same order.
_GEMMA_FALLBACK_KEY_RE = re.compile(r"\w++")
_GEMMA_FALLBACK_COLON_RE = re.compile(r"\s*+:")
_GEMMA_FALLBACK_BOUNDARY_RE = re.compile(r"(?<!\s)(\s*+)(?:,\s*+\w++\s*+:|})")


def _iter_gemma_fallback_items(body):
    """Preserve permissive k:v recovery with one pass over keys/boundaries."""
    boundaries = list(_GEMMA_FALLBACK_BOUNDARY_RE.finditer(body))
    boundary_index = 0
    pos = 0
    newline = body.find("\n")
    while key := _GEMMA_FALLBACK_KEY_RE.search(body, pos):
        colon = _GEMMA_FALLBACK_COLON_RE.match(body, key.end())
        if colon is None:
            pos = key.end()
            continue
        start = colon.end()
        while start < len(body) and body[start].isspace():
            start += 1
        if start < len(body) and body[start] in "\"'":
            start += 1
        while boundary_index < len(boundaries) and boundaries[boundary_index].end(1) < start:
            boundary_index += 1
        if boundary_index == len(boundaries):
            return
        boundary = boundaries[boundary_index]
        end = max(start, boundary.start())
        if 0 <= newline < start:
            newline = body.find("\n", start)
        if newline >= 0 and newline < end:
            pos = key.end()
            continue
        capture_end = end
        if capture_end > start and body[capture_end - 1] in "\"'":
            capture_end -= 1
        yield key.group(0), body[start:capture_end].strip()
        pos = end


def _parse_gemma_tool_call(tool_name: str, body: str) -> Optional[ToolBlock]:
    """Parse a Gemma-style call:tool_name{...} block into a ToolBlock."""
    tool_name = tool_name.strip().lower().replace("-", "_")
    body = body.strip()
    if not body:
        return None

    # Replace custom Gemma string delimiters with standard quotes
    body = body.replace('<|"|>', '"').replace('<|"', '"').replace('"|>', '"')

    # Try standard JSON parsing
    params = {}
    try:
        params = json.loads(body)
        if not isinstance(params, dict):
            params = {}
    except json.JSONDecodeError:
        # Try unquoted keys repair: e.g. {query: "..."} -> {"query": "..."}
        try:
            repaired = re.sub(r'([{,]\s*)(\w+)\s*:', r'\1"\2":', body)
            params = json.loads(repaired)
            if not isinstance(params, dict):
                params = {}
        except Exception:
            # Simple key-value extraction fallback (`B1904`: one pass, see
            # `_iter_gemma_fallback_items`; the last of a repeated key wins).
            params = dict(_iter_gemma_fallback_items(body))

    from src.tool_schemas import function_call_to_tool_block
    return function_call_to_tool_block(tool_name, json.dumps(params))


def _parse_function_model_call(body: str) -> Optional[ToolBlock]:
    """Parse <function_model><function_call>tool</...><parameters>...</...>."""
    name_match = _FUNCTION_MODEL_NAME_RE.search(body or "")
    if not name_match:
        return None
    tool_name = name_match.group(1).strip().lower().replace("-", "_")
    params = "{}"
    for _ms, inner_start, inner_end, _me in _iter_delimited(
        body,
        _FUNCTION_MODEL_PARAMS_OPEN_RE,
        _FUNCTION_MODEL_PARAMS_CLOSE_RE,
    ):
        params = body[inner_start:inner_end].strip() or "{}"
        break
    from src.tool_schemas import function_call_to_tool_block
    return function_call_to_tool_block(tool_name, params)


def _iter_delimited(text, open_re, close_re):
    """Yield ``(match_start, inner_start, inner_end, match_end)`` for each
    non-overlapping ``open_re ... close_re`` pair, scanning strictly forward.

    For the lazy, non-nesting delimiters here this is equivalent to
    ``re.finditer`` of ``open_re([\\s\\S]*?)close_re`` (each opener pairs with
    the first closer after it; the next scan resumes past that closer), but it
    runs in O(n): the moment an opener has no reachable closer, no later opener
    can have one either, so we stop. ``re.finditer`` instead retries from every
    opener and rescans to end-of-string each time -> O(n^2) on attacker-
    controlled "many openers, no closer" model output (CodeQL py/polynomial-redos).

    A whole-string "is the closer present?" guard is not enough: a stale closer
    placed before an opener flood, or a closer with no matching inner delimiter
    (e.g. `[/TOOL_CALL]` but no `}`), keeps the guard true while every opener
    still rescans. Pairing each opener only with a closer *after* it closes both
    holes.
    """
    pos = 0
    while True:
        om = open_re.search(text, pos)
        if om is None:
            return
        cm = close_re.search(text, om.end())
        if cm is None:
            return
        yield om.start(), om.end(), cm.start(), cm.end()
        pos = cm.end()


def _strip_delimited(text: str, open_re, close_re, replacement: str = "") -> str:
    """Replace every ``open_re ... close_re`` span with ``replacement``
    (forward-only; see _iter_delimited). Equivalent to
    ``open_re([\\s\\S]*?)close_re`` ``re.sub(replacement)`` for these
    delimiters, without the O(n^2) rescan on unclosed openers."""
    spans = list(_iter_delimited(text, open_re, close_re))
    if not spans:
        return text
    out = []
    last = 0
    for match_start, _inner_start, _inner_end, match_end in spans:
        out.append(text[last:match_start])
        out.append(replacement)
        last = match_end
    out.append(text[last:])
    return "".join(out)


# `B1902`. The flat `<[^>]+>` tag strip that mail and integration text goes
# through, on `_iter_delimited`. `re.sub(r"<[^>]+>", …)` and its `findall`
# rescan to the end of the text from every `<` that has no `>` after it: an
# HTML part of 80,000 `<` took 8.5 s to strip, and mail is anyone's to send.
_ANGLE_TAG_OPEN_RE = re.compile(r"<")
_NONEMPTY_ANGLE_TAG_OPEN_RE = re.compile(r"<(?=[^>])")
_ANGLE_TAG_CLOSE_RE = re.compile(r">")


def strip_angle_tags(text: str, replacement: str = "", *, allow_empty: bool = False) -> str:
    """Linear equivalent of ``re.sub(r"<[^>]+>", replacement, text)`` (or of
    ``<[^>]*>`` with ``allow_empty``).

    It keeps that cleanup exactly, a nested ``<`` and a malformed tail
    included; it does not read HTML. It stops once no ``>`` is reachable
    instead of rescanning from every ``<`` (upstream Odysseus da3800b6)."""
    opener = _ANGLE_TAG_OPEN_RE if allow_empty else _NONEMPTY_ANGLE_TAG_OPEN_RE
    return _strip_delimited(text, opener, _ANGLE_TAG_CLOSE_RE, replacement)


def iter_angle_tags(text: str):
    """Linear equivalent of ``re.finditer(r"<([^>]+)>", text)``: yield
    ``(start, inner_start, inner_end, end)`` for each tag, ``text[start:end]``
    the whole ``<…>`` and ``text[inner_start:inner_end]`` what is inside it."""
    return _iter_delimited(text, _NONEMPTY_ANGLE_TAG_OPEN_RE, _ANGLE_TAG_CLOSE_RE)


def _iter_named_blocks(text, open_re, close_re):
    """Forward-only equivalent of ``open_re([\\s\\S]*?)close_re`` finditer where
    open_re captures a name in group 1: yield ``(name, body)``, pairing each
    opener with the first ``close_re`` after it. O(n) once no closer is reachable
    from an opener, no later opener has one either (see _iter_delimited), so
    untrusted opener floods can't drive the lazy O(n^2) rescan."""
    pos = 0
    while True:
        om = open_re.search(text, pos)
        if om is None:
            return
        cm = close_re.search(text, om.end())
        if cm is None:
            return
        yield om.group(1), text[om.end():cm.start()]
        pos = cm.end()


def _iter_xml_invoke(text):
    """Forward-only ``<invoke name="..">...</invoke>`` scan (see _iter_named_blocks)."""
    return _iter_named_blocks(text, _XML_INVOKE_OPEN_RE, _XML_INVOKE_CLOSE_RE)


def _iter_backref_blocks(text, open_re, close_any_re, ci=False):
    """Forward-only equivalent of an ``<tag>([\\s\\S]*?)</tag>`` backreference
    finditer (same-name open/close): yield ``(name, body)``, pairing each opener
    with the nearest following matching closer and skipping an opener whose
    closer is unreachable.

    Every closer is indexed by tag name in one linear pass, then each opener
    binary-searches its own name's closer positions. A flood of distinct unclosed
    tag names therefore stays O(n log n) rather than the lazy backref's O(n^2)
    suffix rescan (CodeQL py/polynomial-redos); per-name memoization alone left
    that distinct-name case quadratic. ``close_any_re`` matches ANY closer and
    captures its tag name in group 1; ``ci`` lowercases names for matching, since
    the original backref closer is case-insensitive under re.IGNORECASE."""
    norm = (lambda s: s.lower()) if ci else (lambda s: s)
    closer_starts = {}
    closer_ends = {}
    for cm in close_any_re.finditer(text):
        k = norm(cm.group(1))
        closer_starts.setdefault(k, []).append(cm.start())
        closer_ends.setdefault(k, []).append(cm.end())
    om = open_re.search(text)
    while om is not None:
        name = om.group(1)
        k = norm(name)
        resume = om.end()
        starts = closer_starts.get(k)
        if starts:
            i = bisect.bisect_left(starts, om.end())
            if i < len(starts):
                yield name, text[om.end():starts[i]]
                resume = closer_ends[k][i]
        om = open_re.search(text, resume)


def _iter_xml_direct(text):
    """Forward-only equivalent of ``_XML_DIRECT_TOOL_RE.finditer`` (see
    _iter_backref_blocks)."""
    return _iter_backref_blocks(text, _XML_DIRECT_OPEN_RE, _XML_DIRECT_CLOSE_ANY_RE, ci=True)


def _fenced_calls(text: str) -> List[ToolBlock]:
    """Pattern 1: the calls the reply's fenced code blocks make.

    `parse_tool_blocks` runs them unless an explicit call outranks them, and
    `strip_tool_blocks` asks whether one did (`B1914`)."""
    blocks = []
    for m in _TOOL_BLOCK_RE.finditer(text):
        call = _fenced_tool_call(m)
        if call is None:
            continue
        tag, content = call
        if not content:
            # An empty fence is still an unambiguous call for the email
            # tools — ```list_email_accounts``` with no body is a shape
            # local models really emit for no-arg tools. Dispatch with
            # empty args and let the tool's own validation answer;
            # silently dropping the call left models concluding email was
            # broken. Other tags (bash, python, ...) keep skipping: empty
            # content is nothing to run.
            if tag in BUILTIN_EMAIL_TOOLS:
                blocks.append(ToolBlock(tag, ""))
            continue
        # If a code block's content is an <invoke> XML call (some models wrap
        # tool calls in ```python or ```xml fences), parse the invoke instead.
        if '<invoke' in content:
            for inv_name, inv_body in _iter_xml_invoke(content):
                block = _parse_xml_invoke(inv_name, inv_body)
                if block:
                    blocks.append(block)
            # This fenced block is <invoke> markup, not literal code. Whether or
            # not any call converted, never fall through to append the raw XML as
            # a python/bash block — e.g. a hyphenated/namespaced tool name that
            # _XML_INVOKE_RE's \w+ can't match would otherwise be executed as code.
            continue
        if tag in ("python", "bash"):
            block = (_parse_misfenced_web_lookup(content)
                     or _parse_misfenced_read_file_lookup(content, allow_shell_style=(tag == "bash")))
            if block:
                blocks.append(block)
                continue
        blocks.append(ToolBlock(tag, content))
    return blocks


def _parse_explicit_markup(text: str) -> List[ToolBlock]:
    """Patterns 2-4c: the explicit call markup a model writes as text,
    [TOOL_CALL], <tool_call>/<invoke>, <tool_code>, Gemma and <function_model>.
    The first pattern that makes a call is the reply's."""
    blocks = []

    # Pattern 2: [TOOL_CALL] blocks (only if no fenced blocks found)
    # _iter_delimited scans the delimiter-bounded formats forward-only so
    # untrusted "many openers, no closer" output can't drive the O(n^2)
    # finditer rescan (ReDoS); see its docstring.
    if not blocks:
        for _ms, inner_start, inner_end, _me in _iter_delimited(
            text, _TOOL_CALL_OPEN_RE, _TOOL_CALL_CLOSE_RE
        ):
            block = _parse_tool_call_block(text[inner_start:inner_end])
            if block:
                blocks.append(block)

    # Pattern 3: XML-style <tool_call>/<invoke> blocks
    if not blocks:
        for tool_name, body in _iter_stepfun_tool_calls(text):
            block = _parse_stepfun_tool_call(tool_name, body)
            if block:
                blocks.append(block)
        if blocks:
            return blocks
        # Try wrapped: <tool_call><invoke ...>...</invoke></tool_call>
        # A wrapper body that is JSON (Qwen/Hermes text mode, issue #5187) is
        # parsed as JSON or dropped — never scanned by the XML iterators, so
        # XML-like text inside JSON argument values stays data instead of
        # selecting a different tool.
        json_body_seen = False
        for _ms, inner_start, inner_end, _me in _iter_delimited(
            text, _XML_TOOL_CALL_OPEN_RE, _XML_TOOL_CALL_CLOSE_RE
        ):
            body = text[inner_start:inner_end]
            if _looks_like_json_body(body):
                json_body_seen = True
                block = _parse_json_tool_call_body(body)
                if block:
                    blocks.append(block)
                continue
            for inv_name, inv_body in _iter_xml_invoke(body):
                block = _parse_xml_invoke(inv_name, inv_body)
                if block:
                    blocks.append(block)
            if not blocks:
                for d_name, d_body in _iter_xml_direct(body):
                    block = _parse_xml_direct_tool(d_name, d_body)
                    if block:
                        blocks.append(block)
        # Some local models stream an opening <tool_call> wrapper and a
        # complete inner tool tag, but forget the closing </tool_call>.
        if not blocks:
            for m in _XML_OPEN_TOOL_CALL_RE.finditer(text):
                body = m.group(1)
                if _looks_like_json_body(body):
                    # Same fail-closed rule as above for an unclosed wrapper.
                    json_body_seen = True
                    block = _parse_json_tool_call_body(body)
                    if block:
                        blocks.append(block)
                    break
                for inv_name, inv_body in _iter_xml_invoke(body):
                    block = _parse_xml_invoke(inv_name, inv_body)
                    if block:
                        blocks.append(block)
                if blocks:
                    break
                for d_name, d_body in _iter_xml_direct(body):
                    block = _parse_xml_direct_tool(d_name, d_body)
                    if block:
                        blocks.append(block)
        # Try bare <invoke> without wrapper. Skipped when a JSON wrapper body
        # was seen but produced no block: this rescan covers the full text,
        # wrapper bodies included, and <invoke> markup inside a (possibly
        # malformed) JSON payload must stay data rather than dispatch.
        if not blocks and not json_body_seen:
            for inv_name, inv_body in _iter_xml_invoke(text):
                block = _parse_xml_invoke(inv_name, inv_body)
                if block:
                    blocks.append(block)

    # Pattern 4: <tool_code> blocks (MiniMax-M2.5 style)
    if not blocks:
        for _ms, inner_start, inner_end, _me in _iter_delimited(
            text, _TOOL_CODE_OPEN_RE, _TOOL_CODE_CLOSE_RE
        ):
            block = _parse_tool_code_block(text[inner_start:inner_end])
            if block:
                blocks.append(block)

    # Pattern 4b: Gemma-style <|tool_call|> blocks
    if not blocks:
        for tool_name, body in _iter_named_blocks(
            text, _GEMMA_TOOL_CALL_OPEN_RE, _GEMMA_TOOL_CALL_CLOSE_RE
        ):
            block = _parse_gemma_tool_call(tool_name, "{" + body + "}")
            if block:
                blocks.append(block)

    # Pattern 4c: <function_model> wrapper from local MLX/Exo models.
    if not blocks:
        for _ms, inner_start, inner_end, _me in _iter_delimited(
            text, _FUNCTION_MODEL_OPEN_RE, _FUNCTION_MODEL_CLOSE_RE
        ):
            block = _parse_function_model_call(text[inner_start:inner_end])
            if block:
                blocks.append(block)
    return blocks


# `B1914`. A reply that showed a fenced example and made its call in explicit
# markup ran the example and dropped the call: Pattern 1 came first, and
# Patterns 2-4c ran only when it had found nothing. Measured on `62c93ba2`: the
# owner's Qwen Coder shape, two `<function=write_file>` calls and then "to
# preview it, run ```bash python3 -m http.server 8000```", started the server
# and wrote neither file.
#
# The delimiters of that markup: what opens it (upstream Odysseus 84aa9a91's
# `_contains_explicit_tool_markup`) and what closes it.
_EXPLICIT_TOOL_MARKUP_RE = re.compile(
    r"\[/?TOOL_CALL\]|</?\s*(?:[\w]+:)?(?:tool_call|function_call|invoke|tool_code)\b|"
    r"<\|?tool_call\|?>|<｜tool▁call▁(?:begin|end)｜>|</?function_model>",
    re.IGNORECASE,
)
# A Markdown fence (``` to ```, or to the end when it is never closed), or
# inline code within one line.
_FENCE_OR_CODE_SPAN_RE = re.compile(r"```[\s\S]*?(?:```|\Z)|`[^`\n]*`")


def _explicit_calls_outside_fences(text: str) -> List[ToolBlock]:
    """The calls the reply's explicit markup makes when all of that markup is
    outside its fences and inline code, else none (`B1914`).

    Upstream lets the markup outrank the fences when the reply holds it
    anywhere, so a ```write_file whose content is a fixture with a <tool_call>
    in it ran that call instead of writing the file, and a ```web_search that
    names [TOOL_CALL] searched for nothing. Markup inside a fence is what the
    fence holds, so when there is any, the fences run as they always did. The
    calls are read from the whole reply, so a file's content keeps the fences
    in it. Linear: one pass over the spans, each of them searched once."""
    if not _EXPLICIT_TOOL_MARKUP_RE.search(text):
        return []
    for span in _FENCE_OR_CODE_SPAN_RE.finditer(text):
        if _EXPLICIT_TOOL_MARKUP_RE.search(text, span.start(), span.end()):
            return []
    return _parse_explicit_markup(text)


def parse_tool_blocks(text: str, skip_fenced: bool = False) -> List[ToolBlock]:
    """Extract executable tool blocks from LLM response text.

    Supports multiple formats:
    1. ```bash ... ``` fenced code blocks (standard)
    2. [TOOL_CALL] ... [/TOOL_CALL] blocks (some models)
    3. XML-style <tool_call>/<invoke> blocks
    4. <tool_code> blocks (MiniMax-M2.5 style)
    5. StepFun Step-3 native <｜tool▁call▁begin｜> tokens
    6. DeepSeek DSML markup (normalized to <invoke> first)
    7. Non-native local model fallback: prose mentioning web_search followed by
       bare JSON args, e.g. {"query":"...", "time_filter":"week"}

    `skip_fenced`: when True, Pattern 1 (fenced ```bash/```python/```json code
    blocks) is not matched at all. Native function-calling models (GPT/Claude/
    Grok/Qwen3/DeepSeek-V, etc.) commonly write illustrative fenced examples in
    prose; for those models we trust the structured tool_calls channel for real
    invocations and treat a bare fence as display text rather than an action
    (issue #3222). Patterns 2-5 — explicit [TOOL_CALL]/<invoke>/<tool_code>/DSML
    markup that leaked into content as text — stay fully active regardless,
    since that markup is never an illustrative example and dropping it would
    silently lose real calls (e.g. DeepSeek-V falling back to DSML when it
    can't emit structured tool_calls).

    A reply with a fenced call and explicit markup that makes a call outside
    every fence and inline code runs the markup's calls: the fences were
    examples (`B1914`, `_explicit_calls_outside_fences`).
    """
    blocks = []

    # Normalize DeepSeek DSML markup into standard <invoke> form so the
    # XML patterns below catch it.
    text = _normalize_foreign_tool_markup(text)

    # Pattern 1b: a fenced MCP call, ```mcp__{server}__{tool} + JSON body.
    # Not gated on `skip_fenced`'s illustrative-example reasoning the way
    # Pattern 1 is: a native-tools model writes ```bash examples in prose all
    # the time, and has never once written a fully-qualified `mcp__…__…` fence
    # tag by accident. Dropping it would lose a real call (`B1306`), which is
    # the same judgement Patterns 2-5 already make for explicit markup.
    for m in _MCP_TOOL_BLOCK_RE.finditer(text):
        call = _fenced_mcp_tool_call(m)
        if call is None:
            continue
        blocks.append(ToolBlock(call[0], call[1]))

    # Pattern 1: fenced code blocks (skipped when `skip_fenced` — see docstring).
    fenced = [] if skip_fenced else _fenced_calls(text)
    if fenced:
        # `B1914`. An explicit call outside every fence outranks the fences:
        # they were examples. Markup that makes no call leaves them to run, and
        # Pattern 1b's MCP calls keep the precedence they had over the markup.
        explicit = _explicit_calls_outside_fences(text)
        if explicit:
            return blocks or explicit
        blocks.extend(fenced)

    # Patterns 2-4c: explicit markup, when no fence made a call.
    if not blocks:
        blocks = _parse_explicit_markup(text)

    # Pattern 4d: raw OpenAI-style tool-call JSON leaked as assistant text.
    # Example: {"function":{"arguments":"{\"action\":\"add\"}","name":"manage_memory"},"type":"function"}
    if not blocks:
        block = _parse_raw_openai_tool_call_json(text)
        if block:
            blocks.append(block)

    # Pattern 4e: a bare {"name": …, "arguments": {…}} object as the whole
    # reply, with no wrapper at all. `B1306`: this is the Hermes/Qwen shape
    # without its `<tool_call>` tags, and local servers emit it when their
    # chat template's tool section does not fire. Measured on this tree before
    # the change: `{"name":"web_search","arguments":{…}}` parsed (Pattern 6
    # recognises it, for web tools only), `{"name":"manage_notes",…}` returned
    # `[]`, and `{"name":"mcp__<id>__lookup_raid",…}` returned `[]`.
    # `_parse_json_tool_call_body` is the existing strict reader for exactly
    # this body (`Law 14`), so this is that reader with no wrapper required;
    # its own rules — a string `name`, `arguments` an object when present, and
    # `function_call_to_tool_block` refusing a name it does not know — are what
    # keep an ordinary JSON reply from being read as a call.
    if not blocks:
        block = _parse_json_tool_call_body(text)
        if block:
            blocks.append(block)

    # Pattern 6: local text-model web_search call leaked as prose + bare JSON.
    if not blocks and not skip_fenced:
        raw_web_json = _parse_raw_web_json_lookup(text)
        if raw_web_json:
            blocks.append(raw_web_json[0])

    # Pattern 7: plain `ui_control open_panel notes` line. This commonly comes
    # from weaker native-tool models after reading the tool docs but failing to
    # emit the actual structured call.
    if not blocks:
        m = next(_iter_plain_ui_open_panel(text), None)
        if m:
            blocks.append(ToolBlock("ui_control", f"open_panel {m.group(1).lower()}"))

    return blocks


#: What ends a call written in a reply's text, for `unread_call_in_text`.
_EXPLICIT_CALL_CLOSE_RE = re.compile(
    r"\[/TOOL_CALLS?\]|</\s*(?:\w+:)?(?:tool_calls?|function_calls?|function|invoke|tool_code|function_model)\s*>|"
    r"<\|?/?tool_calls?(?:_end)?\|?>|<｜tool▁calls?▁end｜>",
    re.IGNORECASE,
)
_EXPLICIT_CALL_OPEN_RE = re.compile(
    r"\[TOOL_CALLS?\]|<\s*(?:\w+:)?(?:tool_call|function_call|invoke|tool_code|function_model)\b|"
    r"<function=|<\|?tool_call\|?>|<｜tool▁call▁begin｜>",
    re.IGNORECASE,
)


# What stands after the opener of a call somebody meant: a tool's name in the
# tag itself, or a body of JSON or tags. Not "tags wrap it", not "{...}".
_CALL_NAMED_RE = re.compile(r"""=?[^<>\n]{0,200}?(?:(?<=function)=|\bname\s*=)\s*["']?[\w.:-]+""")
_CALL_BODY_RE = re.compile(r"""(?:[^<>\n]{0,200}>)?\s*(?:[\w.:-]{1,64}\s*)?(?:[{\[]\s*[{\[]?\s*["'\w}]|<\s*/?[a-zA-Z｜])""")
_EXAMPLE_RE = re.compile(r"^(~{3,}+)[^\n]*\n[\s\S]*?(?:^\1|\Z)|^(?: {4}|\t)[^\n]*", re.MULTILINE)


def _went_on(tail: str) -> bool:
    """A paragraph of words after unclosed markup: it was an example."""
    last = re.split(r"\n[ \t]*\n", tail.rstrip())
    return len(last) > 1 and bool(re.search(r"\w", last[-1])) and not re.search(r"[{}<>\[\]]", last[-1])


def unread_call_in_text(text: str) -> bool:
    """`B2940`. Whether a reply that made no call ends on one nobody could read.

    A model with no structured channel writes its calls as markup. One with a
    slip in its JSON, or cut off part way, makes no block, and
    `strip_tool_blocks` takes the markup off the screen, so what was left was
    an empty reply. Asked only when `parse_tool_blocks` found nothing.

    Words about markup are not a call: a reply asked again for nothing is said
    twice. So it has to look like a call (`_CALL_BODY_RE`), stand outside code
    and finished reasoning, and be the last thing in the reply."""
    outside = strip_closed_think_blocks(text or "")
    outside = _FENCE_OR_CODE_SPAN_RE.sub(" ", _EXAMPLE_RE.sub(" ", outside))
    opened = None
    for hit in _EXPLICIT_CALL_OPEN_RE.finditer(outside):
        rest = outside[hit.end() - (1 if hit.group().endswith("=") else 0): hit.end() + 600]
        named = hit.group().endswith("=") or _CALL_NAMED_RE.match(rest)
        cut = not rest.strip(" \n>") and not outside[:hit.start()].rstrip(" ").rpartition("\n")[2]
        if named or cut or _CALL_BODY_RE.match(rest):
            opened = hit
    if opened is None:
        return False
    after = opened.end()
    closed = False
    for m in _EXPLICIT_CALL_CLOSE_RE.finditer(outside, after):
        after, closed = m.end(), True
    return not (outside[after:].strip() if closed else _went_on(outside[after:]))


def strip_tool_blocks(text: str, skip_fenced: bool = False) -> str:
    """Remove executable tool blocks from text for clean display.

    `skip_fenced`: when True, fenced ```bash/```python/```json code blocks
    (Pattern 1) are left intact instead of being stripped. This must mirror
    whatever `skip_fenced` value `parse_tool_blocks` was called with for the
    same response: if a fence wasn't executed as a tool call (because it's an
    illustrative example from a native function-calling model), it shouldn't
    vanish from the persisted/displayed text either — otherwise the example
    streams once and then disappears on reload (issue #3222 follow-up). A
    fence an explicit call outranked (`B1914`) did not run either, and stays.
    Patterns 2-5 + DSML markup are always stripped, since that markup should
    never reach the user regardless of whether it converted to a tool call.
    """
    # Normalize DSML first so its markup gets stripped by the <invoke>
    # / <tool_call> removers below instead of leaking to the user.
    text = _normalize_foreign_tool_markup(text)
    # Keep the executed-vs-illustrative fence distinction (only strip fences
    # that actually dispatched; leave example fences from native models inert
    # but visible), then remove [TOOL_CALL]{...}[/TOOL_CALL] markup.
    # `B1306`. An executed MCP fence is stripped on the same terms, and never
    # gated on `skip_fenced` — Pattern 1b is not either, and a fence that ran
    # must not also be shown (the mirror `_fenced_tool_call` already keeps).
    cleaned = _MCP_TOOL_BLOCK_RE.sub(_strip_executed_mcp_fence, text)
    # `B1914`. A fence an explicit call outranked did not run, so it stays.
    if not skip_fenced and not (_explicit_calls_outside_fences(text) and _fenced_calls(text)):
        cleaned = _TOOL_BLOCK_RE.sub(_strip_executed_fence, cleaned)
    # Forward-only removal mirrors parse_tool_blocks: _strip_delimited pairs each
    # opener with a later closer and stops when none is reachable, so untrusted
    # output can't drive the O(n^2) lazy-rescan (ReDoS); see _iter_delimited.
    cleaned = _strip_delimited(cleaned, _TOOL_CALL_OPEN_RE, _TOOL_CALL_CLOSE_RE)
    cleaned = _strip_stepfun_tool_markup(cleaned)
    cleaned = _strip_delimited(cleaned, _XML_TOOL_CALL_OPEN_RE, _XML_TOOL_CALL_CLOSE_RE)
    cleaned = _XML_OPEN_TOOL_CALL_RE.sub('', cleaned)
    cleaned = _strip_delimited(cleaned, _TOOL_CODE_OPEN_RE, _TOOL_CODE_CLOSE_RE)
    cleaned = _strip_delimited(cleaned, _GEMMA_TOOL_CALL_OPEN_RE, _GEMMA_TOOL_CALL_CLOSE_RE)
    cleaned = _strip_delimited(cleaned, _FUNCTION_MODEL_OPEN_RE, _FUNCTION_MODEL_CLOSE_RE)
    cleaned = _strip_raw_openai_tool_call_json(cleaned)
    cleaned = _QWEN_ROLE_MARKER_RE.sub('', cleaned)
    cleaned = _QWEN_BARE_MARKER_RE.sub(' ', cleaned)
    if not skip_fenced:
        raw_web_json = _parse_raw_web_json_lookup(cleaned)
        if raw_web_json:
            _, (start, end) = raw_web_json
            cleaned = cleaned[:start] + cleaned[end:]
    cleaned = _strip_plain_ui_open_panel(cleaned)
    # Strip bare <invoke> blocks not wrapped in <tool_call>
    cleaned = _strip_bare_invoke_markup(cleaned)
    cleaned = re.sub(r'\n{3,}', '\n\n', cleaned)
    return cleaned.strip()

# A quoted value: the opening quote, then escaped characters or anything but
# that quote, then the same quote. Linear: each character is consumed once.
_QUOTED = r'(["\'])((?:\\.|(?!\1)[^\\])*)\1'
_COMMAND_FLAG_RE = re.compile(r'--command\s+' + _QUOTED, re.DOTALL)
_COMMAND_KEY_RE = re.compile(r'command\s*(?:=>|:|=)\s*' + _QUOTED, re.DOTALL)


def _unquote(match) -> str:
    quote, body = match.group(1), match.group(2)
    return body.replace("\\" + quote, quote)


