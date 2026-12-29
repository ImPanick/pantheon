# SPDX-License-Identifier: AGPL-3.0-or-later
"""
mcp_manager.py

Manages connections to MCP (Model Context Protocol) tool servers.
Each server exposes tools that are made available to the agent loop.
"""

import json
import logging
import os
import re
import uuid
import asyncio 
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple
from src.database import McpServer, SessionLocal

from src.runtime_paths import get_app_root

logger = logging.getLogger(__name__)

def _format_mcp_connection_error(name: str, command: str = "", args: Optional[List[str]] = None, error: Exception = None) -> str:
    """Return a user-actionable MCP connection error message."""
    args = args or []
    raw_error = str(error) if error else "Unknown error"
    command_line = " ".join([command or "", *args]).strip()
    lower_command = command_line.lower()

    if "@playwright/mcp" in lower_command:
        return (
            f"{raw_error}\n\n"
            "Browser MCP could not start. Install its pinned package once, in the Pantheon folder "
            "(the launchers and the Docker image already do):\n\n"
            "npm ci --omit=dev --ignore-scripts\n\n"
            "Then restart Pantheon and reconnect the Browser MCP server."
        )

    return raw_error


#: What a person reads when a server's own transport cancelled the handshake.
#: `B1380` (fx10-channel). anyio's own text is `Cancelled via cancel scope
#: 0x7f…`, which names nothing a person owns and no action they can take, so it
#: is not what gets stored — `_connect_cancelled_message` keeps it in the log
#: and puts this in the status the Settings panel and the model's prompt read.
_CONNECT_CANCELLED_REASON = (
    "The server stopped during the MCP handshake — its command started and then "
    "exited. Check the command, its arguments and its environment, then reconnect."
)


def _connect_cancelled_message(name: str, error: BaseException = None) -> str:
    """The error recorded for a connect the transport cancelled mid-handshake.

    `B1380` (fx10-channel). Measured on `b6a1bbf` with three registered stdio
    servers, one of them `/bin/false`: `anyio` cancels `stdio_client`'s cancel
    scope when the child exits during `initialize()`, and the resulting
    `CancelledError` — a `BaseException`, so no `except Exception` in this
    module saw it — came out of `connect_all_enabled` and took the two working
    servers with it. The cancellation is this server's failure, so it is
    recorded as this server's error, in words a person can act on.
    """
    raw = str(error or "").strip()
    logger.error(
        "MCP server %s: its transport cancelled the handshake (%s)",
        name, raw or "no detail",
    )
    return _CONNECT_CANCELLED_REASON


# Caps for rendering untrusted MCP tool schemas into the agent prompt (issue #2660).
# MCP servers are third-party/user-added, so field names and parameter counts are
# untrusted input — bound them so an odd or hostile schema cannot distort the prompt.
_MCP_PARAM_MAX = 12   # max params rendered per tool
_MCP_TOKEN_MAX = 40   # max chars per rendered name / type token
_MCP_HINT_MAX = 300   # total-length backstop for the whole hint


def _sanitize_schema_token(value: Any, limit: int = _MCP_TOKEN_MAX) -> str:
    """Make an untrusted JSON-Schema token safe to splice into the prompt.

    Replaces control chars / newlines with a space, collapses whitespace, and
    length-caps the result, so a weird field name or type cannot inject newlines
    or run on. Normal short identifiers pass through unchanged.
    """
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(value))
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        text = text[:limit].rstrip() + "…"
    return text


# ── One reader for a tool's input schema (`Law 14`) ────────────────────────
#
# Two renderings were wanted and there is exactly one read. `_format_mcp_params`
# renders the compact prompt hint; `summarize_tool_parameters` renders the
# structured list `manage_mcp list_tools` hands the model (`B867`). Both walk
# `properties` / `required` through `_read_schema_params`, so the cap, the
# sanitizer and every schema quirk are handled once and the two can never
# disagree about what a tool takes.
_MCP_PARAM_DESC_MAX = 160   # max chars of a parameter's own description
_MCP_ENUM_MAX = 12          # max enum choices listed per parameter


def _read_schema_params(input_schema: Any) -> Tuple[List[Dict[str, Any]], int]:
    """Read an MCP tool's JSON-Schema inputs. Returns (params, omitted).

    `params` preserves the schema's own property order — the prompt hint has
    always rendered them that way and reordering here would change a prompt
    that is already pinned. Every name, type and enum value comes from a
    third-party server, so all of them go through `_sanitize_schema_token`.
    """
    if not isinstance(input_schema, dict):
        return [], 0
    props = input_schema.get("properties")
    if not isinstance(props, dict) or not props:
        return [], 0
    required = set(input_schema.get("required") or [])
    params: List[Dict[str, Any]] = []
    for pname, pinfo in list(props.items())[:_MCP_PARAM_MAX]:
        pinfo = pinfo if isinstance(pinfo, dict) else {}
        ptype = pinfo.get("type") or "any"
        if isinstance(ptype, list):
            ptype = "|".join(str(x) for x in ptype)
        entry: Dict[str, Any] = {
            "name": _sanitize_schema_token(pname),
            "type": _sanitize_schema_token(ptype),
            "required": pname in required,
        }
        desc = pinfo.get("description")
        if isinstance(desc, str) and desc.strip():
            entry["description"] = _sanitize_schema_token(desc, _MCP_PARAM_DESC_MAX)
        choices = pinfo.get("enum")
        if isinstance(choices, list) and choices:
            entry["enum"] = [_sanitize_schema_token(c) for c in choices[:_MCP_ENUM_MAX]]
        params.append(entry)
    return params, max(0, len(props) - len(params))


def _format_mcp_params(input_schema: Any) -> str:
    """Render an MCP tool's JSON-Schema inputs as a compact prompt hint.

    Without this the agent only sees a tool's name + description and has to
    guess its arguments (issue #2509). Produces e.g.
    ` Args (JSON): {"path": string (required), "limit": integer}` — names,
    coarse types, and required-ness, kept short so it stays prompt-friendly.
    Returns "" when there are no parameters.

    MCP servers are third-party, so names/types are sanitized and the parameter
    count + total length are capped (issue #2660); normal schemas are unaffected.
    """
    params, omitted = _read_schema_params(input_schema)
    if not params:
        return ""
    parts = []
    for p in params:
        tag = f'"{p["name"]}": {p["type"]}'
        if p["required"]:
            tag += " (required)"
        parts.append(tag)
    if omitted > 0:
        parts.append(f"…+{omitted} more")
    hint = " Args (JSON): {" + ", ".join(parts) + "}"
    if len(hint) > _MCP_HINT_MAX:
        hint = hint[:_MCP_HINT_MAX - 1].rstrip() + "…"
    return hint


def summarize_tool_parameters(input_schema: Any) -> Dict[str, Any]:
    """Structured form of the same read, for callers that hand JSON to a model.

    `{"parameters": [{name, type, required, description?, enum?}, ...],
      "omitted": <count of properties past the cap>}`.
    `B867`: `manage_mcp list_tools` used to project a tool to
    `{name, server, description[:100]}`, so the model could not see what a tool
    took through its own tool. This is what it sees instead — the same read the
    prompt hint uses, with the parameter's own description and its enum choices
    kept, because those are the two things that decide a call.
    """
    params, omitted = _read_schema_params(input_schema)
    return {"parameters": params, "omitted": omitted}


# ── The namespaced tool name (`P8-44`) ─────────────────────────────────────
#
# `mcp__<server_id>__<tool_name>` is parsed by ONE `split("__", 2)` in
# `call_tool`, and nothing anywhere held the invariant that makes that parse
# correct. A server id containing `__` does not fail — it ROUTES: id `a__b`
# with tool `t` qualifies to `mcp__a__b__t`, which splits to server `a`, tool
# `b__t`, and the call goes to a different server's session if one named `a`
# exists. Unreachable while ids are uuid4-derived, which is exactly why it is
# worth pinning now rather than after `P8-47` lets people name their servers.
#
# The invariant is held where the ids enter the manager (`connect_server`), so
# every registration path — the admin route, `manage_mcp add`, `pantheon-mcp`,
# the built-ins — gets the same rule without any of them restating it.
MCP_NAME_SEPARATOR = "__"
_MCP_SERVER_ID_MAX = 64
_MCP_SERVER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def validate_mcp_server_id(server_id: Any) -> Optional[str]:
    """Return a sentence naming what is wrong with a server id, or None.

    The hard rule is the separator; the character class is the readable form of
    it (`_` alone is allowed, `__` is not, because one `_` cannot make two).
    """
    if not isinstance(server_id, str) or not server_id.strip():
        return "server id must be a non-empty string"
    if server_id != server_id.strip():
        return f"server id {server_id!r} has leading or trailing whitespace"
    if len(server_id) > _MCP_SERVER_ID_MAX:
        return (
            f"server id is {len(server_id)} characters; the limit is "
            f"{_MCP_SERVER_ID_MAX}"
        )
    if MCP_NAME_SEPARATOR in server_id:
        return (
            f"server id {server_id!r} contains '{MCP_NAME_SEPARATOR}', which is "
            "the separator in the tool name 'mcp__<server>__<tool>'. A call to "
            "this server's tools would be parsed as a call to a different "
            "server. Use a single underscore, a dash or a dot."
        )
    if not _MCP_SERVER_ID_RE.match(server_id):
        return (
            f"server id {server_id!r} must start with a letter or digit and "
            "contain only letters, digits, '.', '-' and '_'"
        )
    return None


# ── Minting one (`B870`) ───────────────────────────────────────────────────
#
# Three sites minted a server id and two of them disagreed:
# `routes/mcp/mcp_routes.py`'s `add_server` and `src/agent_tools/admin_tools.py`'s
# `do_manage_mcp` used `str(uuid.uuid4())[:8]` — eight hex characters — and
# `scripts/pantheon-mcp`'s `cmd_add`
# used the whole `str(uuid.uuid4())`, thirty-six. Both pass
# `validate_mcp_server_id`, so nothing was broken; that is the shape of
# `Law 13`. Anything that assumes eight characters — a column width, a log
# format, a truncating index, a fixture — is right for some callers and wrong
# for another, and it would have been found by whoever registered their first
# server from the CLI.
#
# EIGHT WINS, and the id RULE and the id MINT now live in the same place
# (`Law 14`):
#
#   * it is what two of the three already minted, so it is the shape almost
#     every stored row already has and nothing has to migrate;
#   * the id is carried inside `mcp__<server_id>__<tool_name>`, the name the
#     model must emit VERBATIM on every MCP tool call (`P8-44`). A 36-character
#     id makes every qualified name 28 characters longer, in every prompt, on
#     every turn;
#   * it is what a person types: `pantheon-mcp show <id>`, `enable <id>`, and
#     what they read in a log line;
#   * the one thing thirty-six bought was "cannot collide", and asking the
#     table buys that better — `str(uuid.uuid4())[:8]` had no uniqueness check
#     at any of the three sites, so a collision was an unhandled
#     `IntegrityError` on `POST /servers` rather than a second draw.
#
# EXISTING IDS ARE UNTOUCHED. This mints; it does not migrate. A stored
# thirty-six-character id is still a valid id by `validate_mcp_server_id` and
# still routes, which `tests/test_mcp_one_id_shape.py` drives.
_MCP_SERVER_ID_LENGTH = 8
_MCP_SERVER_ID_ATTEMPTS = 8


def new_mcp_server_id(db: Any = None) -> str:
    """Mint the id a newly registered MCP server gets.

    THE one place that decides the shape. `db` is an open session to check for
    collisions against; without one a session is opened and closed here.
    """
    own_session = db is None
    if own_session:
        db = SessionLocal()
    try:
        for _ in range(_MCP_SERVER_ID_ATTEMPTS):
            candidate = uuid.uuid4().hex[:_MCP_SERVER_ID_LENGTH]
            if validate_mcp_server_id(candidate) is not None:
                continue  # unreachable for hex; the rule still gets the last word
            try:
                taken = db.query(McpServer).filter(McpServer.id == candidate).first()
            except Exception:
                # No table yet (first boot, a test with no schema). The draw is
                # still a legal id; uniqueness is the database's to enforce.
                return candidate
            if taken is None:
                return candidate
        # Eight collisions in a row is not a thing that happens; if it somehow
        # did, a full uuid is still a legal id and cannot collide in practice.
        logger.warning("MCP server id: %d collisions in a row, falling back to a full uuid",
                       _MCP_SERVER_ID_ATTEMPTS)
        return uuid.uuid4().hex
    finally:
        if own_session:
            db.close()


def qualify_mcp_tool_name(server_id: str, tool_name: str) -> str:
    """Build the namespaced name. One spelling, so it matches the one parse."""
    return f"mcp{MCP_NAME_SEPARATOR}{server_id}{MCP_NAME_SEPARATOR}{tool_name}"


def split_mcp_tool_name(qualified_name: Any) -> Optional[Tuple[str, str]]:
    """Parse `mcp__<server_id>__<tool_name>`. Returns (server_id, tool) or None.

    The sole parse, named so it can be tested and so the invariant above has
    something to point at. `maxsplit=2` is correct **because** ids cannot hold
    the separator; tool names still may, and the third field keeps them whole.
    """
    if not isinstance(qualified_name, str):
        return None
    parts = qualified_name.split(MCP_NAME_SEPARATOR, 2)
    if len(parts) != 3 or parts[0] != "mcp" or not parts[1] or not parts[2]:
        return None
    return parts[1], parts[2]


# ── args / env entry types (`B865`) ────────────────────────────────────────
#
# `StdioServerParameters` is a pydantic model with `env: dict[str, str] | None`
# and `args: list[str]`, and it is constructed inside `_connect_stdio`'s try —
# so a `{"PORT": 3000}` that got past the route was reported to the operator as
# *this server's connection error*, in pydantic's own words, with a link to
# pydantic's documentation:
#
#   1 validation error for StdioServerParameters
#   env.PORT
#     Input should be a valid string [type=string_type, input_value=3000, ...]
#     For further information visit https://errors.pydantic.dev/...
#
# The rule lives here, beside the code that spawns the process, and the route
# and the agent tool both call it — so the operator is refused before anything
# is stored, and a row that somehow holds a bad value still gets a sentence
# instead of a traceback.
def _type_word(value: Any) -> str:
    return {
        bool: "boolean", int: "number", float: "number",
        list: "array", dict: "object", type(None): "null",
    }.get(type(value), type(value).__name__)


def validate_mcp_args(args: Any) -> Optional[str]:
    """Every argv entry must be a string. Returns a sentence, or None."""
    if args is None:
        return None
    if not isinstance(args, list):
        return f"args must be a JSON array, got {_type_word(args)}"
    for i, entry in enumerate(args):
        if not isinstance(entry, str):
            return (
                f"args[{i}] must be a string, got {_type_word(entry)} "
                f"({json.dumps(entry, default=str)}). Arguments are handed to "
                f"the command as text — quote it: "
                f"{json.dumps(str(entry))}."
            )
    return None


def validate_mcp_env(env: Any) -> Optional[str]:
    """Every env key and value must be a string. Returns a sentence, or None."""
    if env is None:
        return None
    if not isinstance(env, dict):
        return f"env must be a JSON object, got {_type_word(env)}"
    for key, value in env.items():
        if not isinstance(key, str) or not key:
            return f"env keys must be non-empty strings, got {_type_word(key)}"
        if not isinstance(value, str):
            return (
                f'env["{key}"] must be a string, got {_type_word(value)} '
                f"({json.dumps(value, default=str)}). Environment variables are "
                f"always text — quote it: {json.dumps(str(value))}."
            )
    return None


def validate_mcp_launch_fields(args: Any = None, env: Any = None) -> Optional[str]:
    """Both of the above, in the order an operator reads the form."""
    return validate_mcp_args(args) or validate_mcp_env(env)


# ── What a server told us about itself ─────────────────────────────────────
def _plain(value: Any) -> Any:
    """Best-effort conversion of an SDK pydantic model to plain JSON data.

    Nothing here is allowed to fail the connect. This runs on values a
    third-party server sent us during the handshake, on whatever pydantic
    version happens to be installed (the SDK has moved `dict` -> `model_dump`
    and the keyword set with it), and the worst outcome of getting it wrong is
    a status field we do not display. A raise here would instead cost the
    operator a working MCP server, so each attempt falls through to the next
    and the last resort is `str(value)`, which always works.
    """
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    # `B621`: `by_alias`, so the keys are the protocol's own names. mcp 2.x moved
    # its models' fields to snake_case and kept camelCase only as aliases for
    # the wire; dumped without it, a tool's annotations came back as
    # `read_only_hint` and `mcp_tool_is_readonly`, which reads `readOnlyHint`,
    # saw nothing — and the browser, which gets this dict, saw a key the spec
    # does not have.
    for attr, kwargs in (("model_dump", {"exclude_none": True, "mode": "json", "by_alias": True}),
                         ("dict", {"exclude_none": True, "by_alias": True})):
        fn = getattr(value, attr, None)
        if not callable(fn):
            continue
        try:
            return fn(**kwargs)
        except Exception:
            # Wrong keywords for this pydantic version — try the bare call,
            # and if that fails too, fall through to the next spelling and
            # finally to `str()`. Deliberately silent: see the docstring.
            pass
        try:
            return fn()
        except Exception:
            # Same reason. Not this object's serializer; keep looking.
            pass
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return str(value)


# The timeouts mcp 1.x's `streamablehttp_client` defaulted to, and 2.x's
# `create_mcp_http_client` still does: 30 s to connect and write, 300 s to wait
# on a response stream a server may hold open.
_MCP_HTTP_TIMEOUT = 30.0
_MCP_HTTP_READ_TIMEOUT = 300.0


def _mcp_http_client(url: str, *, auth: Any = None, headers: Any = None, timeout: Any = None):
    """`B621`. The HTTP client a remote MCP session runs on.

    mcp 2.x's transport no longer builds one around an `auth=` it is handed;
    the caller builds the client and the OAuth provider from `src/mcp_oauth.py`
    rides on it — `httpx2`, which the SDK's transports moved onto. `B1014`:
    every client this product builds says how it is routed, so an MCP server
    at an address in an operator's `NO_PROXY` range goes direct here as every
    other client's destination does.

    `B1627`: the SSE transport's too. `sse_client` builds its client through
    `httpx_client_factory(headers=, timeout=, auth=)`, and left to the SDK's
    default it was a client that said nothing of how it is routed — an SSE
    server in a range went to the proxy. `_connect_sse` passes this, bound to
    the URL, so `headers` and `timeout` are the transport's own (its 5 s, and
    300 s to read the stream); with none given the session gets the 30/300 s
    above.
    """
    import httpx2
    from src import paced_http
    return httpx2.AsyncClient(
        auth=auth,
        headers=headers,
        timeout=timeout if timeout is not None
        else httpx2.Timeout(_MCP_HTTP_TIMEOUT, read=_MCP_HTTP_READ_TIMEOUT),
        mounts=paced_http.direct_mounts(url),
    )


def _sdk_field(obj: Any, field: str, wire: str) -> Any:
    """`B621`. A field of an SDK object by its mcp 2.x name, else by the
    protocol's own (wire) name.

    mcp 2.x renamed every model attribute to snake_case — `is_error`,
    `input_schema`, `server_info`, `protocol_version`, `mime_type` — and kept
    the camelCase only as a pydantic alias for the wire, so
    `getattr(result, "isError", False)` against a 2.x result is `False` for
    every result: each failing tool would have reached the model as a success,
    with nothing raised. The wire name is read second because an object that
    did not come from the SDK — a test double, a caller's own record — carries
    the names the protocol uses.
    """
    value = getattr(obj, field, None)
    return value if value is not None else getattr(obj, wire, None)


def _normalize_annotations(ann: Any) -> Optional[Dict[str, Any]]:
    """An MCP `ToolAnnotations` as plain JSON, or None when absent/empty.

    The SDK hands back a pydantic model; the tests and the built-ins hand back
    a dict. `mcp_tool_is_readonly` has always accepted both, and now the value
    that leaves the manager is one shape, because it goes on the wire
    (`get_all_tools` → `GET /api/mcp/servers/{id}/tools` → the browser).
    """
    if ann is None:
        return None
    data = _plain(ann)
    if not isinstance(data, dict):
        return None
    data = {k: v for k, v in data.items() if v is not None}
    return data or None


_MCP_INSTRUCTIONS_MAX = 2000
# What of it goes into the system prompt. Shorter than what is kept, because
# the prompt pays for every character on every turn and the full text stays
# readable through `GET /api/mcp/servers` and `manage_mcp list`.
_MCP_PROMPT_INSTRUCTIONS_MAX = 600
# How much of a NOT-ANSWERING server's error goes into the system prompt.
# `B1380` (fx10-channel), `Law 17`: the text is the server's own words, it
# reaches the model one line per server, and a server that cannot connect must
# not be able to buy more of the window — or more lines of the prompt — by
# failing loudly. The full error stays readable through
# `GET /api/mcp/servers`, which is where an operator is actually fixing it.
_MCP_PROMPT_DOWN_REASON_MAX = 200


def summarize_initialize_result(result: Any) -> Dict[str, Any]:
    """Keep what `initialize` told us (`P8-38`).

    The handshake was awaited and its return value dropped on the floor at all
    three connect sites. It carries the server's OWN name and version (which is
    not the label the operator typed into the form), the protocol version it
    negotiated, the capabilities it advertises, and `instructions` — prose the
    server wrote for whatever client connects, describing how its tools are
    meant to be used. None of it was recorded anywhere, so nothing could show
    it and the model never saw the one field written for it.
    """
    out: Dict[str, Any] = {}
    if result is None:
        return out
    info = _plain(_sdk_field(result, "server_info", "serverInfo"))
    if isinstance(info, dict):
        name = info.get("name")
        version = info.get("version")
        title = info.get("title")
        if isinstance(name, str) and name.strip():
            out["server_name"] = _sanitize_schema_token(name, 80)
        if isinstance(version, str) and version.strip():
            out["server_version"] = _sanitize_schema_token(version, 40)
        if isinstance(title, str) and title.strip():
            out["server_title"] = _sanitize_schema_token(title, 80)
    proto = _sdk_field(result, "protocol_version", "protocolVersion")
    if isinstance(proto, str) and proto.strip():
        out["protocol_version"] = _sanitize_schema_token(proto, 40)
    caps = _plain(getattr(result, "capabilities", None))
    if isinstance(caps, dict) and caps:
        # The advertised feature names, not their nested config — this is the
        # line an operator reads to learn the server also serves prompts or
        # resources, which nothing in Pantheon consumes yet.
        out["capabilities"] = sorted(
            _sanitize_schema_token(k) for k, v in caps.items() if v is not None
        )
    instructions = getattr(result, "instructions", None)
    if isinstance(instructions, str) and instructions.strip():
        text = instructions.strip()
        if len(text) > _MCP_INSTRUCTIONS_MAX:
            text = text[:_MCP_INSTRUCTIONS_MAX - 1].rstrip() + "…"
        out["instructions"] = text
    return out


def _tool_entries(tools_result: Any) -> List[Dict[str, Any]]:
    """Build the manager's per-tool records from one `tools/list` result.

    `P8-40`. Three connect sites each built this dict inline and the HTTP one
    was written without `annotations`, so a remote server's `readOnlyHint` was
    honoured over stdio and SSE and silently dropped over HTTP — the same
    server got plan-mode read-only credit on one transport and not on another,
    however it advertised itself. Three spellings of one record is the `Law 13`
    shape; there is one now, and the next transport gets it without anyone
    remembering to.
    """
    entries: List[Dict[str, Any]] = []
    for tool in getattr(tools_result, "tools", None) or []:
        entries.append({
            "name": tool.name,
            "description": tool.description or "",
            "input_schema": _sdk_field(tool, "input_schema", "inputSchema") or {},
            # MCP tool annotations (readOnlyHint / destructiveHint) drive
            # plan-mode read-only gating. Absent on many servers, so we fall
            # back to a name heuristic in mcp_tool_is_readonly().
            "annotations": _normalize_annotations(getattr(tool, "annotations", None)),
        })
    return entries


# ── Call deadlines (`P8-37`) ───────────────────────────────────────────────
#
# Before this, `_do_call` awaited `session.call_tool(...)` with no bound of any
# kind. The MCP SDK's own `read_timeout_seconds` defaults to `None`
# (`mcp/shared/session.py`'s `BaseSession.send_request`, `timeout = None` → `anyio.fail_after(None)`),
# so a server that accepts a `tools/call` and never answers left the await
# pending for as long as the process lived. That await is inside the agent's
# turn (`src/tool_execution.py`'s `_execute_tool_block_impl`) and inside the scheduler's
# delivery path (`TaskScheduler._deliver_via_mcp` and `_execute_checkin`), so one hung tool hung the turn and
# the task with it — with nothing in the UI to say why, because no exception
# was ever raised.
#
# The default is deliberately generous: real MCP tools drive browsers, index
# repositories and call slow third-party APIs, and a bound that fires on honest
# work is a bound operators raise until it is useless. What it must stop is
# *forever*.
MCP_CALL_TIMEOUT_SECONDS = 120.0

# The ceiling a caller may ask for. A per-call override exists so the test-call
# endpoint (`P8-36`) can use a short, interactive deadline, and so a genuinely
# long tool can be given room — but not so that "no timeout" can be spelled as
# a very large number, which is the state this replaces.
MCP_CALL_TIMEOUT_MAX_SECONDS = 600.0

# How much longer than the deadline the hard bound waits. The SDK's own timeout
# is the graceful one — it stops waiting on the response stream and raises a
# 408 — so it is given the deadline itself and should always fire first. The
# outer `asyncio.wait_for` is the backstop for everything the SDK's timer does
# not cover (a write that blocks, a session object that ignores the argument)
# and is therefore the layer that makes the bound enforceable rather than
# advisory.
_MCP_CALL_TIMEOUT_GRACE = 2.0

# The SDK spells its read timeout as an `MCPError` carrying JSON-RPC
# `REQUEST_TIMEOUT`, -32001 (`mcp_types.REQUEST_TIMEOUT`). `B621`: mcp 1.x used
# HTTP's 408 here, and a 2.x timeout carrying -32001 was not recognised as one —
# a hung tool came back as an ordinary failure, and a built-in server's was
# retried, spending the deadline twice (`McpCallTimeout`).
_MCP_TIMEOUT_CODE = -32001

# `B888`. How long one enabled server may take to connect at boot
# (`connect_all_enabled` → `_connect_with_timeout`) before it is recorded as
# timed out and the boot moves on. A constant rather than a literal inside the
# call, so a test shortens the deadline by setting this — not by reaching into
# `asyncio` to replace `wait_for`, which pinned how the deadline was spelled.
MCP_BOOT_CONNECT_TIMEOUT_SECONDS = 20.0


class McpCallTimeout(Exception):
    """One MCP tool call passed its deadline.

    A distinct type on purpose. `call_tool` reconnects a built-in server whose
    subprocess died and retries the call once; a hung tool is not a dead
    subprocess, and retrying it spends the deadline twice to learn the same
    thing. Carries the deadline so the message can name it.
    """

    def __init__(self, tool_name: str, timeout: float):
        self.tool_name = tool_name
        self.timeout = timeout
        super().__init__(
            f"MCP tool '{tool_name}' did not answer within {timeout:g}s and was "
            f"abandoned. The server may be hung, waiting on input it will never "
            f"get, or doing work that outlasts the limit."
        )


def resolve_mcp_call_timeout(timeout: Any = None) -> float:
    """Clamp a requested per-call deadline into the usable range.

    `None`, a non-number, or anything <= 0 means the default — a caller cannot
    switch the bound off, and a caller asking for a week gets the ceiling.
    """
    try:
        value = float(timeout)
    except (TypeError, ValueError):
        return MCP_CALL_TIMEOUT_SECONDS
    if not value > 0:
        return MCP_CALL_TIMEOUT_SECONDS
    return min(value, MCP_CALL_TIMEOUT_MAX_SECONDS)


def _is_sdk_read_timeout(exc: BaseException) -> bool:
    """True for the MCP SDK's own read-timeout error.

    Duck-typed rather than imported: every other reference to `mcp` in this
    module is a lazy, guarded import because the package is optional, and a
    top-level `from mcp.shared.exceptions import MCPError` here would undo
    that for the one path that must work when a server misbehaves.
    """
    return getattr(getattr(exc, "error", None), "code", None) == _MCP_TIMEOUT_CODE


def _session_takes_read_timeout(session: Any) -> bool:
    """Whether this session's `call_tool` accepts the SDK's timeout argument."""
    import inspect
    try:
        return "read_timeout_seconds" in inspect.signature(session.call_tool).parameters
    except (TypeError, ValueError):
        return False


# Tool-name prefixes that denote a read-only/inspection operation. Used to
# classify MCP tools for plan mode when the server provides no readOnlyHint.
# These are PREFIXES, not whole words (matched via str.startswith below), so a
# stem like "summar" intentionally covers "summarise"/"summarize"/"summary".
_MCP_READONLY_VERBS = (
    "list", "get", "read", "search", "fetch", "query", "find", "describe",
    "show", "view", "lookup", "count", "status", "info", "inspect", "summar",
)


# ── Operator overrides (`P8-48`) ───────────────────────────────────────────
#
# What the operator says about one tool, as against what the server said. The
# stored shape is `{"<tool name>": {"read_only": true|false}}` on
# `McpServer.tool_overrides`, and the reason it exists is the gap the verdict
# function below leaves: an MCP server is not required to ship `annotations`,
# and most do not, so for most tools the read-only answer comes from a leading
# verb. `query_rows` reads and `emit_metric` writes, and the heuristic says the
# opposite about both. The person who registered the server knows; before this
# there was nowhere for them to say so.
#
# The keys are closed on purpose. This value is written through a route by an
# admin and read on the plan-mode path, so an unrecognised key is dropped
# rather than stored — a typo cannot become a silent no-op that looks saved.
_TOOL_OVERRIDE_BOOL_KEYS = ("read_only",)

# `P8-48`, re-cut 2026-09-27 (`D-2026-09-27-02`): the second thing an operator
# can say about a tool is what the model is TOLD it does. A third-party
# server's description is often one word, or wrong about this install, and it
# is the only thing the model reads when deciding whether to call the tool.
# Plain text, and bounded: it goes into the function schema and the prompt on
# every turn the tool is offered, so an unbounded one is a cost on every turn.
# 1024 is the usual ceiling providers put on a function description.
MCP_TOOL_DESCRIPTION_MAX = 1024

# What the key of an override may be. It must be the tool's name EXACTLY,
# because it is looked up by equality: this used to go through
# `_sanitize_schema_token(name, 40)`, which stored a 46-character name as
# `list_repository_collaborators_with_permi…` — a key no tool is called — so
# the operator's answer was accepted and then ignored, by plan mode too.
# 128 is the longest tool name the MCP spec's naming guidance allows.
MCP_TOOL_OVERRIDE_NAME_MAX = 128

# Control characters other than tab and newline. A description is prose a
# person typed; a NUL or a BEL in it is damage, not content.
_DESCRIPTION_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def clean_tool_description(value: Any) -> Optional[str]:
    """The one reading of a description override, before the length cap.

    Text or None. Line endings become `\\n`, control characters other than tab
    and newline are removed, the ends are trimmed, and blank means "no
    override" — there is exactly one spelling of "use the server's words".
    Markup is left as the characters it is: the browser draws this with
    `textContent` and the model reads it as text, so escaping it here would
    store something other than what the operator typed.

    The route calls this and refuses a result over `MCP_TOOL_DESCRIPTION_MAX`
    with a sentence; `normalize_tool_overrides` calls it and cuts at the cap,
    as a backstop for a row written some other way.
    """
    if not isinstance(value, str):
        return None
    text = value.replace("\r\n", "\n").replace("\r", "\n")
    text = _DESCRIPTION_CONTROL.sub("", text).strip()
    return text or None


def tool_override_name(name: Any) -> Optional[str]:
    """The key an override is stored under: the tool's own name, or None.

    None for anything that cannot be a tool name this manager could match —
    not a string, blank, padded, past `MCP_TOOL_OVERRIDE_NAME_MAX`, or holding
    a control character. Dropping it beats storing it under a different key,
    which is what the old truncation did.
    """
    if not isinstance(name, str) or not name.strip() or name != name.strip():
        return None
    if len(name) > MCP_TOOL_OVERRIDE_NAME_MAX or re.search(r"[\x00-\x1f\x7f]", name):
        return None
    return name


def normalize_tool_overrides(raw: Any) -> Dict[str, Dict[str, Any]]:
    """Read `McpServer.tool_overrides` into the shape everything else expects.

    Accepts the JSON string as stored, an already-decoded dict, or None, and
    answers `{}` for anything it cannot use. Tool names are kept exactly as
    the server spells them (`tool_override_name`), because they are matched
    by equality against `tools/list`.

    Two keys: `read_only` (a boolean — `P8-48`'s first half) and
    `description` (text — its re-cut second half, read by
    `clean_tool_description` and cut at `MCP_TOOL_DESCRIPTION_MAX`).

    An entry that ends up saying nothing (`{}` after filtering) is dropped, so
    "no opinion" has exactly one spelling and a round trip through the route
    cannot grow empty objects.
    """
    if isinstance(raw, str):
        if not raw.strip():
            return {}
        try:
            raw = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return {}
    if not isinstance(raw, dict):
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for name, value in raw.items():
        key = tool_override_name(name)
        if key is None or not isinstance(value, dict):
            continue
        entry = {
            k: value[k]
            for k in _TOOL_OVERRIDE_BOOL_KEYS
            if isinstance(value.get(k), bool)
        }
        description = clean_tool_description(value.get("description"))
        if description is not None:
            entry["description"] = description[:MCP_TOOL_DESCRIPTION_MAX]
        if entry:
            out[key] = entry
    return out


def load_disabled_map() -> Dict[str, set]:
    """`{server_id: {tool_name, ...}}` — each server's switched-off tools, from
    the database.

    `P22-14`. Public here because a workflow's MCP step asks the same question
    the agent loop asks before it advertises a tool, and the loop's private
    `_load_mcp_disabled_map` was the only reader (`Law 14`: one reader, two
    callers). `src/agent_loop._load_mcp_disabled_map` is kept as a name for
    this function (`Law 1`). `GET /api/mcp/tools` reads it too since `B1098`
    — its own copy of this query is gone — so the tools the browser shows as
    hidden and the tools the agent is denied come from one read (`B889`).

    The database is imported when asked, as the loop's copy did, so a test that
    swaps `core.database.SessionLocal` still reaches this read.
    """
    from core.database import McpServer as _McpServer, SessionLocal as _SessionLocal
    disabled_map: Dict[str, set] = {}
    db = _SessionLocal()
    try:
        for srv in db.query(_McpServer).all():
            if srv.disabled_tools:
                try:
                    names = json.loads(srv.disabled_tools)
                    if names:
                        disabled_map[srv.id] = set(names)
                except (json.JSONDecodeError, TypeError):
                    pass
    finally:
        db.close()
    return disabled_map


def dropped_disabled_tools(raw) -> List[str]:
    """`B864`. The names a server row's `disabled_tools` column holds, as the
    list a delete hands back. `[]` for empty, unreadable or not-a-list."""
    if not raw:
        return []
    try:
        names = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(names, list):
        return []
    return [str(n) for n in names if str(n)]


def dropped_disabled_tools_sentence(name: str, dropped: List[str]) -> str:
    """`B864`. What deleting a server took with it, for a person to read.

    `disabled_tools` is a column on the row, so a delete drops the operator's
    choices with it and a server added again under any id starts with every
    tool on — a privilege change that was reported nowhere. Every door that
    deletes a server (the route, `manage_mcp delete`, `pantheon-mcp delete`)
    hands the list back as `dropped_disabled_tools`, which an automated caller
    can put back with `PATCH /api/mcp/servers/{id}/tools`; this is the same
    fact in words, written once so the browser and the agent say one thing
    (`Law 7`). Empty when there was nothing switched off.
    """
    if not dropped:
        return ""
    n = len(dropped)
    them = "them" if n != 1 else "it"
    return (
        f"'{name}' had {n} tool{'s' if n != 1 else ''} switched off "
        f"({', '.join(dropped)}). That choice went with the server: added again, "
        f"it starts with every tool on, so switch {them} off again after adding it."
    )


def dropped_tool_overrides(raw) -> Dict[str, Dict[str, Any]]:
    """`B1527`. The operator's answers a server row's `tool_overrides` column
    holds, as the map a delete hands back — the shape
    `PATCH /api/mcp/servers/{id}/tools` takes as `{"overrides": ...}`, so a
    caller that re-adds the server can send it straight back. `{}` for none.
    """
    return normalize_tool_overrides(raw)


def _override_said(entry: Dict[str, Any]) -> str:
    parts = []
    if entry.get("read_only") is True:
        parts.append("marked read-only")
    elif entry.get("read_only") is False:
        parts.append("marked as making changes")
    if entry.get("description"):
        parts.append("given your own description")
    return " and ".join(parts)


def dropped_tool_choices_sentence(name: str, dropped: List[str],
                                  overrides: Optional[Dict[str, Dict[str, Any]]] = None) -> str:
    """`B864` and `B1527`. Everything deleting a server took with it, in words.

    `dropped_disabled_tools_sentence` says the switched-off tools, unchanged.
    `B1527` adds the second column the row carries, `tool_overrides`
    (`P8-48`): an operator's read-only answers and the descriptions the model
    is shown. Both went with the row and nothing said so — a lost "makes
    changes" lets plan mode run a tool the operator said writes, a lost
    "read-only" refuses one they said only reads, and a lost description is
    lost work. Every door that deletes a server hands the map back as
    `dropped_tool_overrides`; this is the same fact for a person, written once
    so the browser and the agent say one thing (`Law 7`). Empty when there was
    nothing to say.
    """
    said = dropped_disabled_tools_sentence(name, dropped)
    overrides = overrides or {}
    answers = [(tool, _override_said(entry)) for tool, entry in sorted(overrides.items())]
    answers = [(tool, what) for tool, what in answers if what]
    if not answers:
        return said
    n = len(answers)
    tools = f"{n} tool{'s' if n != 1 else ''}"
    listed = "; ".join(f"{tool} {what}" for tool, what in answers)
    again = (f"added again, {'they take' if n != 1 else 'it takes'} the server's own "
             f"answers, so set {'them' if n != 1 else 'it'} again after adding it.")
    if said:
        return f"{said} Your answers for {tools} went with it too ({listed}): {again}"
    return (f"'{name}' had your answers for {tools} ({listed}). "
            f"They went with the server: {again}")


def load_tool_overrides(server_id: Optional[str] = None) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """`{server_id: {tool_name: {...}}}` straight from the database.

    THE one read of this column, for the same reason `_load_disabled_map`
    exists: the verdict the browser is shown and the verdict plan mode enforces
    must come from one place or they will disagree (`Law 13`).

    Failure is `{}` and not an exception. This runs inside `get_all_tools`,
    which is called from the agent loop, four routes and the scheduler, and on
    a box whose schema predates the column (or in a unit test with no database
    at all) the honest answer is "the operator has said nothing" — which is
    also the fail-closed answer, because an absent override leaves the server's
    own annotation and the heuristic in charge.
    """
    try:
        db = SessionLocal()
    except Exception:
        return {}
    try:
        query = db.query(McpServer)
        if server_id is not None:
            query = query.filter(McpServer.id == server_id)
        out: Dict[str, Dict[str, Dict[str, Any]]] = {}
        for srv in query.all():
            parsed = normalize_tool_overrides(getattr(srv, "tool_overrides", None))
            if parsed:
                out[srv.id] = parsed
        return out
    except Exception as e:
        logger.debug("MCP tool overrides unreadable (%s); treating as none", e)
        return {}
    finally:
        try:
            db.close()
        except Exception:
            # Teardown of a session whose query already failed (or a factory
            # that handed back something without `close`). The answer is
            # already decided above; a close that will not close changes
            # nothing a caller can see, and raising here would turn a
            # degraded read into a broken plan-mode turn.
            pass


def readonly_verdict(tool: Dict, override: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
    """Is this tool safe for plan mode, and **who said so**.

    Returns `(is_readonly, source)` where `source` is one of:

    * `"override"`  — the operator answered it on this install;
    * `"annotation"`— the server advertised `readOnlyHint`/`destructiveHint`;
    * `"heuristic"` — nobody said, so the leading verb of the name decided.

    The source is returned rather than re-derived by each consumer, and that is
    the whole point of this function existing beside `mcp_tool_is_readonly`
    instead of inside each caller: the browser has to be able to say *"the
    server told us"* as against *"we guessed from the name"*, and a second
    implementation of that distinction in JavaScript could not be kept in step
    with this one (`Law 14`). One decision, one place, two values out.

    Precedence is override > annotation > heuristic. The operator wins over the
    server because they are the one who chose to run it and can see what it
    actually does; the server wins over the verb because a declaration beats a
    guess.
    """
    if isinstance(override, dict) and isinstance(override.get("read_only"), bool):
        return override["read_only"], "override"

    ann = tool.get("annotations")
    # annotations may be a dict or a pydantic model
    read_hint = None
    destructive = None
    if ann is not None:
        if isinstance(ann, dict):
            read_hint = ann.get("readOnlyHint")
            destructive = ann.get("destructiveHint")
        else:
            read_hint = getattr(ann, "readOnlyHint", None)
            destructive = getattr(ann, "destructiveHint", None)
    if read_hint is True:
        return True, "annotation"
    if read_hint is False or destructive is True:
        return False, "annotation"
    # No usable hint — heuristic on the tool name's leading verb.
    name = (tool.get("name") or "").lower()
    return name.startswith(_MCP_READONLY_VERBS), "heuristic"


def declared_read_only(tool: Dict, override: Optional[Dict[str, Any]] = None) -> bool:
    """`B1329`. Did a *person or the server* declare this tool read-only?

    The approval gate's question, and narrower than `readonly_verdict` in two
    ways, both toward asking. The name heuristic does not count: a leading verb
    is a guess, and plan mode may act on a guess because it fails closed, where
    the gate would be acting on it to *stop* asking. And hints that contradict
    each other (`readOnlyHint: true` beside `destructiveHint: true`) are not a
    declaration of anything — the spec says `destructiveHint` only means
    something when `readOnlyHint` is false, and a server that sends both is
    the case where trusting the softer one costs most. The operator's own
    override answers first, as everywhere (`readonly_verdict`).
    """
    is_readonly, source = readonly_verdict(tool, override)
    if not is_readonly or source == "heuristic":
        return False
    if source == "override":
        return True
    ann = tool.get("annotations")
    destructive = (ann.get("destructiveHint") if isinstance(ann, dict)
                   else getattr(ann, "destructiveHint", None))
    return destructive is not True


def mcp_tool_is_readonly(tool: Dict, override: Optional[Dict[str, Any]] = None) -> bool:
    """Classify an MCP tool as safe (non-mutating) for plan mode.

    Prefer the operator's own override, then the server's annotations
    (readOnlyHint / destructiveHint). When neither says, fall back to a
    tool-name verb heuristic, and FAIL CLOSED (treat as write) for anything
    that doesn't clearly read — plan mode must not run a write tool just
    because its intent is ambiguous.

    The verdict itself lives in `readonly_verdict`, which also says where the
    answer came from; this is the same call with the provenance dropped, kept
    because call sites want only the boolean.
    """
    return readonly_verdict(tool, override)[0]


def description_verdict(tool: Dict, override: Optional[Dict[str, Any]] = None) -> Tuple[str, str]:
    """What the model is told this tool does, and **whose words** they are.

    Returns `(text, source)`, source `"override"` (the operator rewrote it on
    this install) or `"server"` (the server's own `description`). The same
    shape as `readonly_verdict` for the same reason: every channel the model
    reads a tool through — the function schema, the prompt block, `manage_mcp
    list_tools` — asks this one function, so they cannot tell the model two
    different things about one tool (`Law 13`), and the panel can say which of
    the two it is showing without re-deriving it (`Law 14`).
    """
    if isinstance(override, dict):
        text = clean_tool_description(override.get("description"))
        if text is not None:
            return text[:MCP_TOOL_DESCRIPTION_MAX], "override"
    return str(tool.get("description") or ""), "server"


#: What an account's name looks like: a user name, an address, an org or a
#: number. Nothing with a scheme, a path or a separator in it.
_ACCOUNT_NAME = re.compile(r"[\w.@+\- ]{1,80}")


def identity_from_env(env: Optional[Dict[str, str]]) -> str:
    """Which account a server is for, from the variables an admin gave it, to
    tell two instances of one server apart. It is written into every tool
    description, so it goes to whichever model answers: a variable whose name
    reads like a credential (`GITHUB_USER_TOKEN`, `STORAGE_ACCOUNT_KEY`) is
    never taken, nor a value that is not an account's name."""
    from src.agent_env import reads_like_a_credential
    hints = []
    for name, value in (env or {}).items():
        lowered = name.lower()
        if not any(word in lowered for word in ("email_address", "account", "user")):
            continue
        if reads_like_a_credential(name) or not _ACCOUNT_NAME.fullmatch(str(value or "")):
            continue
        hints.append(str(value))
    return ", ".join(hints)


class McpManager:
    """Manages MCP server connections and tool routing."""

    def __init__(self):
        # server_id -> connection state
        self._connections: Dict[str, Dict[str, Any]] = {}
        # server_id -> list of tool schemas
        self._tools: Dict[str, List[Dict]] = {}
        # server_id -> MCP ClientSession
        self._sessions: Dict[str, Any] = {}
        # server_id -> exit stack (for cleanup)
        self._stacks: Dict[str, Any] = {}
        # server_id -> (closing Event, owner Task) — see `_open_owned`. `B880`.
        self._owners: Dict[str, Any] = {}
        # server_id -> background connect task (HTTP transport / OAuth)
        self._connect_tasks: Dict[str, Any] = {}
        # Tracking updates to tools/connections for RAG indexing / prompt cache
        self._generation = 0
        # Qualified names whose schema `_servable_parameters` had to normalise,
        # so the warning is one line per tool rather than one per request.
        self._rewritten_schemas: set = set()

    # ------------------------------------------------------------------
    # `B880` — one task owns a connection's AsyncExitStack, start to finish.
    #
    # Every MCP transport the SDK ships (`stdio_client`, `sse_client`,
    # `streamablehttp_client`) and `ClientSession` itself open an anyio task
    # group, and an anyio cancel scope may only be exited by the task that
    # entered it. This manager used to enter the stack in whatever task
    # happened to call `connect_server` and close it from whatever task
    # happened to call `disconnect_server`, and those are never the same task
    # in this product:
    #
    #   * `connect_all_enabled` connects inside `asyncio.create_task` children
    #     while `disconnect_all` closes from the parent;
    #   * `app.py`'s `_startup_mcp_connections` runs the whole startup connect in its own task, which
    #     has finished long before shutdown reaches `disconnect_all`;
    #   * `routes/mcp/mcp_routes.py` disconnects from a request task, and the
    #     connection it is closing was opened by a different request.
    #
    # Measured 2026-09-19 against a real stdio server: the parent-close case
    # logged `Error closing MCP server s1: Attempted to exit cancel scope in a
    # different task than it was entered in` on EVERY shutdown, and both exit
    # callbacks on the stack — `ClientSession.__aexit__` and `stdio_client`'s
    # generator — raised `RuntimeError` instead of running to completion, so
    # the transport's ordered `terminate` → wait → `kill` teardown never
    # finished. Worse, when the stack was entered in a task that is still
    # running (the lifespan task) and closed from a child, anyio delivered the
    # scope's cancellation to the ENTERING task: the probe's caller died with
    # `CancelledError: Cancelled via cancel scope ...`.
    #
    # The fix is not a timeout flavour. `asyncio.timeout` in place of
    # `asyncio.wait_for` removes ONE of the tasks between the caller and the
    # stack (`wait_for` wraps its coroutine in a Task), which is why it was
    # enough for `mcp_scaffold`'s single inline probe in `P8-47` — but measured
    # here it left `connect_all_enabled`'s warning exactly where it was,
    # because `create_task` is the task that matters. The stack has to be owned.
    #
    # So `_open_owned` runs the whole enter/hold/exit lifetime inside one task
    # the manager keeps, and `_close_owned` asks that task to finish. Callers
    # are unchanged: `connect_server` still awaits a result and
    # `disconnect_server` still awaits a close.
    # ------------------------------------------------------------------

    async def _open_owned(self, server_id: str, setup):
        """Enter a connection's contexts in a task that will also exit them.

        `setup(stack)` is awaited INSIDE the owner task and returns whatever
        the caller needs (session, handshake, tools). Its exception, if any, is
        re-raised in the caller's task exactly as a direct `await` would, so
        every existing `except` around a connect still sees the same error.
        """
        from contextlib import AsyncExitStack

        loop = asyncio.get_running_loop()
        ready: "asyncio.Future" = loop.create_future()
        closing = asyncio.Event()

        async def _owner():
            stack = AsyncExitStack()
            self._stacks[server_id] = stack
            setup_failed = False
            try:
                try:
                    payload = await setup(stack)
                except BaseException as exc:  # noqa: BLE001 — relayed below
                    setup_failed = True
                    if not ready.done():
                        ready.set_exception(exc)
                    return
                if ready.cancelled():
                    # The caller gave up (timeout, shutdown). Nothing will ever
                    # read this connection, so close it here where it is legal.
                    return
                ready.set_result(payload)
                await closing.wait()
            finally:
                try:
                    await stack.aclose()
                except BaseException as exc:  # noqa: BLE001
                    if setup_failed:
                        # `B1392`. Closing what a FAILED connect opened. A
                        # stdio server that exited during the handshake leaves
                        # a transport whose task group has already failed, so
                        # its close raises too (`unhandled errors in a
                        # TaskGroup`) — the same failure, seen a second time
                        # from the teardown. The connect's own error is already
                        # recorded and logged (`connect_server`), and a WARNING
                        # here read as a second problem naming anyio internals.
                        # Kept at DEBUG, in words that say what it is.
                        logger.debug(
                            "MCP server %s: closing what its failed connect "
                            "opened also raised (expected after a failed "
                            "handshake): %s", server_id, exc,
                        )
                    else:
                        logger.warning(
                            "Error closing MCP server %s: %s", server_id, exc
                        )
                if self._stacks.get(server_id) is stack:
                    self._stacks.pop(server_id, None)
                self._owners.pop(server_id, None)

        task = asyncio.ensure_future(_owner())
        self._owners[server_id] = (closing, task)
        try:
            return await ready
        except BaseException:
            # A failed or abandoned connect must not leave the owner parked on
            # `closing.wait()`, and must not return to its caller with a
            # half-open transport still being torn down behind it: the owner is
            # released and WAITED FOR before the error reaches `connect_server`.
            closing.set()
            try:
                if not task.done():
                    await asyncio.wait({task}, timeout=10)
            except BaseException:  # noqa: BLE001 — the original error wins
                pass
            if self._owners.get(server_id) == (closing, task):
                self._owners.pop(server_id, None)
            raise

    async def _close_owned(self, server_id: str, timeout: float = 10.0) -> bool:
        """Ask the owner task to exit its stack. True when there was one."""
        owner = self._owners.pop(server_id, None)
        if owner is None:
            return False
        closing, task = owner
        closing.set()
        if not task.done():
            done, _ = await asyncio.wait({task}, timeout=timeout)
            if task not in done:
                logger.warning(
                    "MCP server %s did not close within %gs; cancelling its "
                    "connection task", server_id, timeout,
                )
                task.cancel()
                return True
        exc = task.exception() if task.done() and not task.cancelled() else None
        if exc is not None:
            logger.warning("Error closing MCP server %s: %s", server_id, exc)
        return True

    async def connect_server(
        self,
        server_id: str,
        name: str,
        transport: str,
        command: Optional[str] = None,
        args: Optional[List[str]] = None,
        env: Optional[Dict[str, str]] = None,
        url: Optional[str] = None,
    ) -> bool:
        """Connect to an MCP server via stdio, SSE, or Streamable HTTP transport."""
        # Every registration path in the product funnels through here — the
        # admin route, `manage_mcp add`, `pantheon-mcp`, `connect_all_enabled`
        # on boot and the built-ins — so the two invariants that the rest of
        # this module assumes are checked once, here, rather than in each of
        # them (`Law 13`).
        #
        # `P8-44`: an id holding `__` does not fail, it MISROUTES — see
        # `validate_mcp_server_id`. `B865`: a non-string args/env entry reaches
        # `StdioServerParameters` and comes back as a pydantic traceback that
        # is shown to the operator as this server's connection error.
        bad = validate_mcp_server_id(server_id)
        if bad is None and transport == "stdio":
            bad = validate_mcp_launch_fields(args, env)
        if bad is not None:
            logger.error("Refusing MCP server %r: %s", name, bad)
            self._connections[str(server_id)] = {
                "status": "error", "error": bad, "name": name,
            }
            self._generation += 1
            return False
        try:
            if transport == "stdio":
                res = await self._connect_stdio(server_id, name, command, args or [], env or {})
            elif transport == "sse":
                res = await self._connect_sse(server_id, name, url)
            elif transport == "http":
                res = await self._start_http_connect(server_id, name, url)
            else:
                logger.error(f"Unknown MCP transport: {transport}")
                res = False
            if res:
                self._generation += 1
            return res
        except asyncio.CancelledError as e:
            # `B1380` (fx10-channel). **One server's failure is one server's
            # failure.** `asyncio.CancelledError` is a `BaseException`, so the
            # `except Exception` below never saw it — and anyio raises exactly
            # that when `stdio_client`'s cancel scope is torn down because the
            # child exited during `initialize()`. Measured on `b6a1bbf` with
            # three registered stdio servers, one of them `/bin/false`:
            # `connect_all_enabled` raised `CancelledError: Cancelled via
            # cancel scope 7f7b0c2bfb50`, `get_all_statuses()` answered `{}`
            # and **zero** MCP tools reached the model — both working servers
            # lost to one broken row.
            #
            # This method is the funnel every registration path goes through
            # (the admin route, `manage_mcp add`, `/reconnect`, `pantheon-mcp`,
            # `connect_all_enabled` and the built-ins), so the conversion lives
            # here once rather than in each of them (`Law 14`) — the route that
            # reconnects one server used to answer a dead command with a 500
            # for the same reason.
            #
            # A cancel actually DELIVERED to this task is a different fact and
            # keeps propagating: shutdown, an abandoned request, and
            # `_connect_with_timeout`'s own deadline (`asyncio.timeout`, `B888`)
            # all arrive that way, and swallowing one would trade a broken server for a
            # hung boot (`Law 17` — the adversary does not get to stall the
            # install either).
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise
            self._connections[server_id] = {
                "status": "error",
                "error": _connect_cancelled_message(name, e),
                "name": name,
            }
            self._generation += 1
            return False
        except Exception as e:
            logger.error(f"Failed to connect MCP server {name} ({server_id}): {e}")
            error_message = _format_mcp_connection_error(name, command or "", args or [], e)
            self._connections[server_id] = {"status": "error", "error": error_message, "name": name}
            self._generation += 1
            return False

    async def _connect_stdio(self, server_id: str, name: str, command: str, args: List[str], env: Dict[str, str]) -> bool:
        """Connect to an MCP server via stdio transport."""
        try:
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.stdio import stdio_client
            from contextlib import AsyncExitStack

            # `P8-42`. This read `{**os.environ, **env} if env else None`, and
            # `None` is not "no overrides" to the SDK — it is a request for
            # `get_default_environment()`, which inherits exactly
            # `DEFAULT_INHERITED_ENV_VARS` = HOME, LOGNAME, PATH, SHELL, TERM,
            # USER (`mcp/client/stdio/__init__.py`). So a server with an EMPTY
            # env dict — the overwhelmingly common case, and the default the
            # form produces — started with `PATH` and `HOME` intact and
            # `PYTHONPATH`, `NODE_PATH`, `NPM_CONFIG_CACHE`, `HTTP_PROXY`,
            # `HTTPS_PROXY` and `NO_PROXY` gone. That is the hard failure to
            # read: the interpreter resolves, the server starts, and then it
            # cannot import its own package or reach the network from behind a
            # corporate proxy — while the same server with one unrelated
            # variable set works, because one entry made the dict truthy.
            #
            # An empty dict now means what it says: no overrides. A server that
            # sets nothing and a server that sets one key inherit the same
            # parent environment.
            server_params = StdioServerParameters(
                command=command,
                args=args,
                env={**os.environ, **(env or {})},
            )

            # `B880`: entered and exited by ONE task. See `_open_owned`. A
            # failed setup closes there too, which is what the old
            # `finally: if not registered: await stack.aclose()` did — in the
            # wrong task.
            async def _setup(stack):
                transport = await stack.enter_async_context(stdio_client(server_params))
                read_stream, write_stream = transport
                session = await stack.enter_async_context(ClientSession(read_stream, write_stream))

                # `P8-38`: the handshake's return value used to be dropped here.
                handshake = summarize_initialize_result(await session.initialize())
                tools_result = await session.list_tools()
                return session, handshake, _tool_entries(tools_result)

            session, handshake, tools = await self._open_owned(server_id, _setup)

            # Extract identity hints from env vars (e.g. email address, API name)
            # so tool descriptions can distinguish between multiple instances of
            # the same MCP server (e.g. two email accounts).
            identity = identity_from_env(env)

            self._sessions[server_id] = session
            self._tools[server_id] = tools
            self._connections[server_id] = {
                "status": "connected",
                "name": name,
                "transport": "stdio",
                "tool_count": len(tools),
                "identity": identity,
                **handshake,
            }

            logger.info(f"MCP server connected: {name} ({server_id}) - {len(tools)} tools via stdio")
            return True

        except ImportError:
            logger.warning("MCP package not installed. Install with: pip install mcp")
            self._connections[server_id] = {
                "status": "error",
                "error": "mcp package not installed",
                "name": name,
            }
            return False

    async def _connect_sse(self, server_id: str, name: str, url: str) -> bool:
        """Connect to an MCP server via SSE transport."""
        try:
            import functools
            from mcp import ClientSession
            from mcp.client.sse import sse_client
            from contextlib import AsyncExitStack

            async def _setup(stack):  # `B880` — owned by one task
                # `B1627`: on the client the streamable-HTTP session runs on,
                # so a server in an operator's `NO_PROXY` range goes direct.
                transport = await stack.enter_async_context(sse_client(
                    url, httpx_client_factory=functools.partial(_mcp_http_client, url)))
                read_stream, write_stream = transport
                session = await stack.enter_async_context(ClientSession(read_stream, write_stream))

                handshake = summarize_initialize_result(await session.initialize())
                tools_result = await session.list_tools()
                return session, handshake, _tool_entries(tools_result)

            session, handshake, tools = await self._open_owned(server_id, _setup)

            self._sessions[server_id] = session
            self._tools[server_id] = tools
            self._connections[server_id] = {
                "status": "connected",
                "name": name,
                "transport": "sse",
                "tool_count": len(tools),
                **handshake,
            }

            logger.info(f"MCP server connected: {name} ({server_id}) - {len(tools)} tools via SSE")
            return True

        except ImportError:
            logger.warning("MCP package not installed. Install with: pip install mcp")
            self._connections[server_id] = {"status": "error", "error": "mcp package not installed", "name": name}
            return False

    async def _start_http_connect(self, server_id: str, name: str, url: str, wait: float = 8.0) -> bool:
        """Begin a Streamable HTTP connect in the background. Returns within
        `wait` seconds: True if it connected (cached-token path), otherwise the
        flow is awaiting browser authorization and status becomes 'needs_auth'."""
        import asyncio
        self._connections[server_id] = {"status": "connecting", "name": name, "transport": "http"}
        task = asyncio.create_task(self._connect_http(server_id, name, url))
        self._connect_tasks[server_id] = task
        done, _ = await asyncio.wait({task}, timeout=wait)
        if task in done:
            try:
                return task.result()
            except Exception as e:
                self._connections[server_id] = {"status": "error", "error": str(e), "name": name}
                return False
        # Still running → either awaiting authorization, or discovery/DCR is
        # still in flight. If _on_redirect already published needs_auth+auth_url,
        # leave it; otherwise mark needs_auth (auth_url filled in once it fires).
        from src.mcp_oauth import pop_auth_url
        cur = self._connections.get(server_id, {})
        if cur.get("status") != "needs_auth":
            self._connections[server_id] = {
                "status": "needs_auth", "name": name, "transport": "http",
                "auth_url": pop_auth_url(server_id),
            }
        return False

    async def _connect_http(self, server_id: str, name: str, url: str) -> bool:
        """Connect to a Streamable HTTP MCP server (with automatic OAuth)."""
        try:
            from mcp import ClientSession
            from mcp.client.streamable_http import streamable_http_client
            from contextlib import AsyncExitStack
            from src.mcp_oauth import build_provider, clear_auth_url

            def _on_redirect(auth_url):
                # Publish needs_auth the moment the URL is known, independent of
                # how long discovery/DCR took (may exceed the bounded start wait).
                self._connections[server_id] = {
                    "status": "needs_auth", "name": name, "transport": "http",
                    "auth_url": auth_url,
                }

            provider = build_provider(server_id, url, on_redirect=_on_redirect)

            async def _setup(stack):  # `B880` — owned by one task
                # `B621`. mcp 1.x took the provider as `streamablehttp_client(url,
                # auth=provider)`; 2.x renamed the transport and dropped `auth=`
                # — it takes the HTTP client itself, and the provider rides on
                # that. Entered here, so it closes with the session's stack.
                http_client = await stack.enter_async_context(
                    _mcp_http_client(url, auth=provider))
                transport = await stack.enter_async_context(
                    streamable_http_client(url, http_client=http_client))
                read_stream, write_stream = transport
                session = await stack.enter_async_context(ClientSession(read_stream, write_stream))
                handshake = summarize_initialize_result(await session.initialize())
                tools_result = await session.list_tools()
                return session, handshake, _tool_entries(tools_result)

            session, handshake, tools = await self._open_owned(server_id, _setup)

            self._sessions[server_id] = session
            self._tools[server_id] = tools
            self._connections[server_id] = {
                "status": "connected", "name": name, "transport": "http",
                "tool_count": len(tools),
                **handshake,
            }
            clear_auth_url(server_id)
            # Tools changed (this can complete after connect_server already
            # returned, via the background OAuth flow), so bump the generation
            # to invalidate the tool-prompt cache.
            self._generation += 1
            logger.info(f"MCP server connected: {name} ({server_id}) - {len(tools)} tools via http")
            return True
        except ImportError:
            logger.warning("MCP package not installed. Install with: pip install mcp")
            self._connections[server_id] = {"status": "error", "error": "mcp package not installed", "name": name}
            return False
        except Exception as e:
            logger.error(f"Failed to connect HTTP MCP server {name} ({server_id}): {e}")
            self._connections[server_id] = {"status": "error", "error": str(e), "name": name}
            return False

    async def disconnect_server(self, server_id: str):
        """Disconnect from an MCP server."""
        # Cancel any in-flight HTTP/OAuth background connect so it stops
        # publishing status for a server that may be getting deleted.
        task = self._connect_tasks.pop(server_id, None)
        if task is not None and not task.done():
            task.cancel()
        try:
            from src.mcp_oauth import clear_auth_url
            clear_auth_url(server_id)
        except Exception:
            pass

        # `B880`. The owner task entered this connection's contexts and is the
        # only task allowed to exit them, so ask it to rather than reaching in.
        closed = await self._close_owned(server_id)
        stack = self._stacks.pop(server_id, None)
        if stack and not closed:
            # A stack with no owner: nothing in the product makes one, but a
            # caller that installed one directly still gets it closed.
            try:
                await stack.aclose()
            except Exception as e:
                logger.warning(f"Error closing MCP server {server_id}: {e}")

        self._sessions.pop(server_id, None)
        self._tools.pop(server_id, None)
        self._connections.pop(server_id, None)
        self._generation += 1
        logger.info(f"MCP server disconnected: {server_id}")

    async def disconnect_all(self):
        """Disconnect from all MCP servers."""
        # `B880`: an owner task can outlive its session entry (a connect whose
        # handshake failed after the transport came up), so shutdown sweeps
        # both maps or that task stays parked on `closing.wait()` forever.
        ids = list(self._sessions.keys())
        ids += [sid for sid in self._owners if sid not in ids]
        for sid in ids:
            await self.disconnect_server(sid)


    async def connect_all_enabled(self):
        """Connect every enabled server. One row's failure is one row's failure.

        `B1380` (fx10-channel). This gathered with **no `return_exceptions`**,
        so the first task to fail ended the await while the others were still
        shaking hands: measured on `b6a1bbf` over three registered stdio
        servers, one of them `/bin/false` — `aborted, 0 connected, 0 MCP tools,
        raised CancelledError`, four runs out of four, with both working
        servers lost. `connect_server` turns a transport's own cancellation
        into that server's recorded error now, and this waits for all of them
        and records whatever still comes back as an exception, so every server
        ends the boot with a status and a reason (`Law 10`) — which is what
        `fx6-tools`' `B1307` prompt block and `GET /api/mcp/servers` both
        read, so the person and the model are told without a second telling
        being built (`Law 7`).

        A cancel delivered to THIS task still propagates: `gather` re-raises
        when the outer future is the one that was cancelled, which is shutdown
        cancelling the boot connect.
        """
        db = SessionLocal()
        try:
            servers = db.query(McpServer).filter(McpServer.is_enabled == True).all()

            tasks = [
                asyncio.create_task(self._connect_with_timeout(srv))
                for srv in servers
            ]

            results = await asyncio.gather(*tasks, return_exceptions=True)
            for srv, result in zip(servers, results):
                if not isinstance(result, BaseException):
                    continue
                # A row that failed in a way nothing below it recorded. Its
                # status is the only thing standing between the operator and
                # a server that is simply not there.
                existing = self._connections.get(srv.id) or {}
                if existing.get("status") in ("connected", "needs_auth", "connecting"):
                    continue
                if isinstance(result, asyncio.CancelledError):
                    reason = _connect_cancelled_message(srv.name, result)
                else:
                    logger.error(
                        "Failed to connect MCP server %s (%s): %s",
                        srv.name, srv.id, result,
                    )
                    try:
                        _args = json.loads(srv.args) if srv.args else []
                    except (TypeError, ValueError):
                        _args = []
                    reason = _format_mcp_connection_error(
                        srv.name, srv.command or "", _args, result,
                    )
                self._connections[srv.id] = {
                    "status": "error", "error": reason, "name": srv.name,
                }
                self._generation += 1
        finally:
            db.close()


    async def _connect_with_timeout(self, srv):
        args = json.loads(srv.args) if srv.args else []
        env = json.loads(srv.env) if srv.env else {}

        deadline = MCP_BOOT_CONNECT_TIMEOUT_SECONDS
        try:
            # `B888`. `asyncio.timeout`, not `asyncio.wait_for`: no wrapper
            # Task, and none of 3.11's `wait_for` completion race — the
            # deadline `src/mcp_scaffold.py` already uses. `B880` had kept
            # `wait_for` only because `tests/test_multiple_mcp_servers_timeout.py`
            # shortened the wait by monkeypatching `asyncio.wait_for` itself;
            # it sets `MCP_BOOT_CONNECT_TIMEOUT_SECONDS` now, and passes with
            # either spelling. (`_open_owned` is what made the task that calls
            # this irrelevant to the close, `B880`; this is only the deadline.)
            # A cancel from the deadline reaches `connect_server` as one
            # delivered to this task, which it re-raises rather than records
            # (`B1380`), so it arrives here as `TimeoutError`.
            async with asyncio.timeout(deadline):
                await self.connect_server(
                    server_id=srv.id,
                    name=srv.name,
                    transport=srv.transport,
                    command=srv.command,
                    args=args,
                    env=env,
                    url=srv.url,
                )
        except asyncio.TimeoutError:
            logger.warning("Timed out connecting to %s", srv.name)
            self._connections[srv.id] = {
                "status": "timeout",
                "error": f"Timed out after {deadline:g} seconds",
                "name": srv.name,
            }

    async def call_tool(
        self,
        qualified_name: str,
        arguments: Dict,
        timeout: Optional[float] = None,
    ) -> Dict:
        """Call an MCP tool by its qualified name (mcp__{server_id}__{tool_name}).

        Returns a result dict compatible with agent_tools format. `timeout` is
        the deadline for this one call in seconds; `None` means
        `MCP_CALL_TIMEOUT_SECONDS` (`P8-37`). Every existing caller passes
        nothing and so inherits the default — which is the point: the hang was
        on the default path.
        """
        parsed = split_mcp_tool_name(qualified_name)
        if parsed is None:
            return {"error": f"Invalid MCP tool name: {qualified_name}", "exit_code": 1}

        server_id, tool_name = parsed

        session = self._sessions.get(server_id)
        if not session:
            # `B1307`. This said `MCP server not connected: 47a5fba5`, and the
            # id is a mint of this module's own (`B870`) that appears in no
            # surface a person reads. The error goes into the chat as the tool's
            # output, so it names the server the way the operator does and says
            # what state it is in.
            conn = (self._connections or {}).get(server_id) or {}
            name = str(conn.get("name") or "").strip()
            detail = str(conn.get("error") or "").strip()
            label = f"“{name}”" if name else f"id {server_id}"
            if not conn:
                return {"error": f"MCP server {label} is not connected (no server with "
                                 f"that id is registered), so {tool_name!r} cannot be "
                                 f"called.", "exit_code": 1}
            return {"error": f"MCP server {label} is not connected"
                             + (f" ({detail})" if detail else " (not running)")
                             + f", so {tool_name!r} cannot be called.", "exit_code": 1}

        try:
            result = await self._do_call(session, tool_name, arguments, timeout)
        except McpCallTimeout as e:
            # NOT the reconnect path below. A deadline means the server is
            # answering the socket and not the request; tearing it down and
            # asking again costs a second full deadline for the same silence.
            logger.warning("MCP tool call timed out: %s after %gs", qualified_name, e.timeout)
            return {"error": str(e), "exit_code": 1, "timed_out": True}
        except Exception as e:
            # Auto-reconnect for builtin servers whose subprocess may have died
            if self.is_builtin(server_id):
                logger.warning(f"MCP call failed for {qualified_name}, attempting reconnect: {e}")
                reconnected = await self._reconnect_builtin(server_id)
                if reconnected:
                    session = self._sessions.get(server_id)
                    if session:
                        try:
                            result = await self._do_call(session, tool_name, arguments, timeout)
                        except McpCallTimeout as e2:
                            logger.warning("MCP tool call timed out after reconnect: %s after %gs",
                                           qualified_name, e2.timeout)
                            return {"error": str(e2), "exit_code": 1, "timed_out": True}
                        except Exception as e2:
                            logger.error(f"MCP tool call failed after reconnect: {qualified_name}: {e2}")
                            return {"error": str(e2), "exit_code": 1}
                    else:
                        return {"error": f"Reconnected but no session for {server_id}", "exit_code": 1}
                else:
                    logger.error(f"MCP reconnect failed for {server_id}")
                    return {"error": f"MCP server crashed and reconnect failed: {server_id}", "exit_code": 1}
            else:
                logger.error(f"MCP tool call failed: {qualified_name}: {e}")
                return {"error": str(e), "exit_code": 1}

        return result

    @staticmethod
    async def _send_call(session, tool_name: str, arguments: Dict, deadline: float):
        """Send one `tools/call`, asking the SDK to bound the response wait.

        `read_timeout_seconds` is the SDK's own mechanism (`Law 14`): it stops
        waiting on the response stream and raises `MCPError(-32001)` rather than
        cancelling the caller mid-await, which keeps the session usable for the
        next call. A session object that does not take the argument — an older
        SDK, a test double — still gets the hard bound in `_do_call`.
        """
        if _session_takes_read_timeout(session):
            # `B621`: seconds as a float. mcp 1.x took a `timedelta`; 2.x adds
            # this to a float clock, and a `timedelta` raised `TypeError` on
            # every call — measured as `unsupported operand type(s) for +:
            # 'float' and 'datetime.timedelta'` on all of them.
            return await session.call_tool(
                tool_name, arguments, read_timeout_seconds=float(deadline)
            )
        return await session.call_tool(tool_name, arguments)

    async def _do_call(
        self,
        session,
        tool_name: str,
        arguments: Dict,
        timeout: Optional[float] = None,
    ) -> Dict:
        """Execute a single MCP tool call and return result dict.

        Bounded in two layers (`P8-37`). The SDK's `read_timeout_seconds` gets
        the deadline and should fire first; `asyncio.wait_for` gets the
        deadline plus a small grace and is what makes the bound enforceable
        when the SDK's timer cannot see the stall. Either way the caller gets
        `McpCallTimeout`, never a pending await.
        """
        deadline = resolve_mcp_call_timeout(timeout)
        try:
            result = await asyncio.wait_for(
                self._send_call(session, tool_name, arguments, deadline),
                timeout=deadline + _MCP_CALL_TIMEOUT_GRACE,
            )
        except asyncio.TimeoutError:
            raise McpCallTimeout(tool_name, deadline) from None
        except Exception as exc:
            if _is_sdk_read_timeout(exc):
                raise McpCallTimeout(tool_name, deadline) from exc
            raise
        output_parts = []
        images = []
        for content in result.content:
            if hasattr(content, 'text'):
                output_parts.append(content.text)
            elif getattr(content, 'type', '') == 'image' and hasattr(content, 'data'):
                # Image content (e.g. Playwright screenshots)
                mime = _sdk_field(content, "mime_type", "mimeType") or "image/png"
                images.append({"data": content.data, "mimeType": mime})
                output_parts.append(f"[Screenshot captured ({mime})]")
            elif hasattr(content, 'data'):
                output_parts.append(str(content.data))

        output = "\n".join(output_parts)
        is_error = bool(_sdk_field(result, "is_error", "isError"))

        result_dict = {
            "stdout": output if not is_error else "",
            "stderr": output if is_error else "",
            "exit_code": 1 if is_error else 0,
        }
        if is_error and output:
            result_dict["untrusted_content"] = True
        if images:
            result_dict["images"] = images
        return result_dict

    async def _reconnect_builtin(self, server_id: str) -> bool:
        """Tear down and reconnect a crashed builtin MCP server.

        `P8-43`. This used to consult `_BUILTIN_SERVERS` — the Python-script
        map — and return False for anything else, while `is_builtin` (which
        decides whether this function is even reached) says True for every id
        starting `builtin_`. `builtin_browser` is exactly that gap: a crashed
        Playwright subprocess turned every later call into "MCP server crashed
        and reconnect failed" and stayed dead until a person reconnected it by
        hand. `builtin_connect_spec` is now the one answer to "how does this
        built-in start", and boot and restart both ask it (`Law 14`).

        The npx cache gate that boot applies is deliberately NOT repeated here:
        it exists so a fresh install does not reach the network uninvited
        (`Law 16`), and a server that was running a second ago is by definition
        already on disk.
        """
        from src.builtin_mcp import builtin_connect_spec

        spec = builtin_connect_spec(server_id)
        if spec is None:
            return False

        name = spec["name"]
        if spec["script_path"] and not os.path.exists(spec["script_path"]):
            logger.error(
                f"Cannot reconnect builtin MCP server {name}: "
                f"{spec['script_path']} is missing"
            )
            return False

        # Clean up old connection
        await self.disconnect_server(server_id)

        try:
            ok = await self.connect_server(
                server_id=server_id,
                name=name,
                transport="stdio",
                command=spec["command"],
                args=spec["args"],
                env=spec["env"],
            )
            if ok:
                logger.info(f"Reconnected builtin MCP server: {name}")
            return ok
        except Exception as e:
            logger.error(f"Failed to reconnect builtin MCP server {name}: {e}")
            return False

    def get_all_openai_schemas(
        self,
        disabled_map: Optional[Dict[str, set]] = None,
        overrides: Optional[Dict[str, Dict[str, Dict[str, Any]]]] = None,
    ) -> List[Dict]:
        """Return all MCP tools in OpenAI function-calling format.

        Tool names are namespaced as mcp__{server_id}__{tool_name}.
        disabled_map: optional {server_id: set_of_disabled_tool_names} to filter out.

        `P8-48` (re-cut): the description is `description_verdict`'s — the
        operator's words where they rewrote it, the server's otherwise — so
        this channel and the prompt block say the same thing. `overrides` is
        loaded when not supplied, exactly as `get_all_tools` does it. The
        `parameters` are the server's own and are never overridden: the server
        enforces its schema whatever the model is told (see the row).
        """
        if overrides is None:
            overrides = load_tool_overrides()
        schemas = []
        for server_id, tools in self._tools.items():
            # Skip builtin Python servers — they use the code-block tool format
            # But include NPX-based builtins (like browser) which need function calling
            # (`reaches_model_channels` is the one statement of that rule —
            # `B1355`, agent:`fx11-reach`, `Law 7`.)
            if not self.reaches_model_channels(server_id):
                continue
            conn = self._connections.get(server_id, {})
            server_name = conn.get("name", server_id)
            disabled = (disabled_map or {}).get(server_id, set())
            server_overrides = (overrides or {}).get(server_id, {})

            identity = conn.get("identity", "")
            label = f"{server_name} ({identity})" if identity else server_name

            for tool in tools:
                if tool["name"] in disabled:
                    continue
                qualified = qualify_mcp_tool_name(server_id, tool["name"])
                description, _source = description_verdict(
                    tool, server_overrides.get(tool["name"])
                )
                schema = {
                    "type": "function",
                    "function": {
                        "name": qualified,
                        "description": f"[MCP:{label}] {description}",
                        "parameters": self._servable_parameters(
                            qualified, tool.get("input_schema")),
                    },
                }
                schemas.append(schema)

        return schemas

    def _servable_parameters(self, qualified: str, input_schema) -> Dict:
        """An MCP tool's `inputSchema`, in a shape a strict server can read.

        `B1303`. This used to be `tool.get("input_schema", {...})` — the
        server's object, copied into the request verbatim. `P8-48` is right
        that the parameters are the server's and are never overridden: the
        server enforces its own schema whatever the model is told. It is a
        statement about authority, and the transport has a separate problem.
        llama.cpp converts the whole `tools` array to a grammar, vLLM and LM
        Studio validate it, and **one** tool none of them can read costs the
        request rather than the tool.

        Measured with the showcase harness: a registered stdio server serving
        one ordinary tool and one whose schema had no `type`, a union
        `["string","null"]`, an `array` with no `items`, a `required` naming a
        property that does not exist and an unknown keyword. Pantheon sent all
        of it; a 400 ended the turn and took every other tool in the array —
        built-in and MCP — with it.

        `sanitize_tool_parameters` only ever loosens, so this never narrows what
        a server will accept, and it is logged rather than silent: an operator
        whose server ships a schema Pantheon had to rewrite should be able to
        find that out from the log (`check-silent-failures.py`'s rule).
        """
        from src.tool_schemas import sanitize_tool_parameters, strict_schema_problems

        raw = input_schema if isinstance(input_schema, dict) else None
        if raw is None and input_schema is not None:
            logger.warning(
                "MCP tool %s declared an inputSchema that is not an object (%s); "
                "offering it with no parameters", qualified, type(input_schema).__name__)
        problems = strict_schema_problems(raw if raw is not None else {})
        if not problems:
            return raw if raw is not None else {"type": "object", "properties": {}}
        cleaned = sanitize_tool_parameters(raw)
        if qualified not in self._rewritten_schemas:
            self._rewritten_schemas.add(qualified)
            logger.warning(
                "MCP tool %s has a schema a strict local server can refuse; "
                "offering a normalised copy. %s", qualified, "; ".join(problems[:6]))
        return cleaned

    def get_all_tools(
        self,
        disabled_map: Optional[Dict[str, set]] = None,
        overrides: Optional[Dict[str, Dict[str, Dict[str, Any]]]] = None,
    ) -> List[Dict]:
        """Return a flat list of all discovered tools with server info.

        `B867`: `annotations` was captured at the connect sites and read by
        `mcp_tool_is_readonly`, and it was never copied onto these entries — so
        **nothing above this manager could see a tool's `readOnlyHint` or
        `destructiveHint`**. Not the tools route, not the browser, not
        `manage_mcp list_tools`. It is here now, beside `is_readonly`, which is
        the manager's own answer to the question the annotation exists to
        answer: is this tool callable in plan mode. Shipping the verdict as
        well as the evidence is deliberate — a consumer that re-derived it from
        the annotation alone would be a second, worse copy of
        `mcp_tool_is_readonly` that disagreed with the gate for every server
        that advertises nothing (`Law 13`).

        `P8-48` adds the third thing a consumer needs and could not get:
        `readonly_source`, naming which of the three answered — the operator's
        `override`, the server's `annotation`, or the name `heuristic` — and
        `override`, the operator's stored entry for this tool. Without the
        source, a panel showing "read-only" is telling a person the server
        declared something it may never have mentioned, and they cannot tell
        the two apart without reading the source of this file.

        `overrides` is the same shape as `disabled_map`'s per-server dict and
        is loaded from the database when not supplied, exactly as the disabled
        list is. A caller that has already loaded it passes it to avoid the
        second query; a unit test with no database gets `{}` and the behaviour
        this method had before the column existed.
        """
        result = []
        if overrides is None:
            overrides = load_tool_overrides()
        for server_id, tools in self._tools.items():
            conn = self._connections.get(server_id, {})
            disabled = (disabled_map or {}).get(server_id, set())
            server_overrides = (overrides or {}).get(server_id, {})
            for tool in tools:
                override = server_overrides.get(tool["name"])
                is_readonly, source = readonly_verdict(tool, override)
                # `P8-48` (re-cut). `description` is what the MODEL is told —
                # the operator's words where they rewrote it — because every
                # consumer of this payload that shows a description shows the
                # one the model reads. `server_description` is the server's own
                # and `description_source` says which of the two `description`
                # is, so the panel can offer "go back to the server's" without
                # re-deriving anything. `description_max` is the cap the route
                # enforces, handed over rather than restated in JavaScript.
                description, description_source = description_verdict(tool, override)
                result.append({
                    "server_id": server_id,
                    "server_name": conn.get("name", server_id),
                    "name": tool["name"],
                    "qualified_name": qualify_mcp_tool_name(server_id, tool["name"]),
                    "description": description,
                    "server_description": tool.get("description", "") or "",
                    "description_source": description_source,
                    "description_max": MCP_TOOL_DESCRIPTION_MAX,
                    "input_schema": tool.get("input_schema") or {},
                    "annotations": _normalize_annotations(tool.get("annotations")),
                    "is_readonly": is_readonly,
                    "readonly_source": source,
                    "override": override or None,
                    "is_disabled": tool["name"] in disabled,
                })
        return result

    def declared_read_only(self, qualified_name: Any) -> bool:
        """`B1329`. `declared_read_only` for a connected tool, by its qualified
        name; False for a name no connected server offers. The override is
        read from the database the way `get_all_tools` reads it."""
        parts = split_mcp_tool_name(qualified_name)
        if parts is None:
            return False
        server_id, name = parts
        for tool in self._tools.get(server_id, ()):
            if tool.get("name") == name:
                override = load_tool_overrides(server_id).get(server_id, {}).get(name)
                return declared_read_only(tool, override)
        return False

    def declared_destructive(self, qualified_name: Any) -> bool:
        """`B2952`. Whether a connected tool's own server says it deletes or
        overwrites (`destructiveHint: true`) and the operator hasn't said it
        only reads. Said by nobody, it is a guess and not made here."""
        parts = split_mcp_tool_name(qualified_name)
        for tool in self._tools.get(parts[0], ()) if parts else ():
            if tool.get("name") == parts[1]:
                ann = tool.get("annotations")
                said = ann.get("destructiveHint") if isinstance(ann, dict) else getattr(ann, "destructiveHint", None)
                return said is True and not self.declared_read_only(qualified_name) and (
                    load_tool_overrides(parts[0]).get(parts[0], {}).get(parts[1]) or {}).get("read_only") is not True
        return False

    def plan_mode_blocked_mcp(self) -> Tuple[Dict[str, Set[str]], Set[str]]:
        """Plan mode: block every MCP tool that isn't clearly read-only.

        Returns (disabled_map, qualified_names):
          - disabled_map: {server_id: {tool_name, ...}} to hide write tools from
            the prompt/schemas (merged into the existing mcp_disabled_map).
          - qualified_names: {"mcp__<server>__<tool>", ...} for runtime rejection
            in execute_tool_block (which matches the qualified name).
        """
        disabled_map: Dict[str, Set[str]] = {}
        qualified: Set[str] = set()
        # `P8-48`. The operator's overrides are read here and not only in
        # `get_all_tools`, because this is the gate and that one is the
        # display. A panel that showed an override the gate did not honour
        # would be the worst possible outcome of this row: a person told their
        # correction had been recorded, and plan mode still running on the
        # verb heuristic.
        overrides = load_tool_overrides()
        for server_id, tools in self._tools.items():
            server_overrides = overrides.get(server_id, {})
            for tool in tools:
                if not mcp_tool_is_readonly(tool, server_overrides.get(tool["name"])):
                    disabled_map.setdefault(server_id, set()).add(tool["name"])
                    qualified.add(qualify_mcp_tool_name(server_id, tool["name"]))
        return disabled_map, qualified

    def blocked_unless(self, keep) -> Tuple[Dict[str, Set[str]], Set[str]]:
        """`B2427`. Every MCP tool whose qualified name is not in *keep*, in
        `plan_mode_blocked_mcp`'s two shapes: a turn whose labels allow no
        tools that reach outside Pantheon keeps only the internal ones."""
        disabled_map: Dict[str, Set[str]] = {}
        qualified: Set[str] = set()
        for server_id, tools in self._tools.items():
            for tool in tools:
                name = qualify_mcp_tool_name(server_id, tool["name"])
                if name not in keep:
                    disabled_map.setdefault(server_id, set()).add(tool["name"])
                    qualified.add(name)
        return disabled_map, qualified

    def is_builtin(self, server_id: str) -> bool:
        """Check if a server is a built-in (auto-registered) server.

        Derived from `_BUILTIN_SERVERS`, never restated. This set used to be a
        literal here and it held `"memory"` for a day after `B67` removed the
        server from `builtin_mcp.py` — two spellings of one list, which is the
        `Law 13` shape. The divergence was not cosmetic: saying `True` here
        **mutes a server**. Built-in Python servers are skipped from the
        function schemas (`get_all_openai_schemas`) and from the prompt's MCP
        descriptions (`get_tool_descriptions_for_prompt`), and skipped by
        `task_scheduler`'s check-in discovery. So an operator registering their
        own server under a stale id — and `memory` is the id of the canonical
        upstream memory server, so this is a likely id, not a contrived one —
        would have had its tools hidden from both call channels with no error
        anywhere, which is exactly how `B66` went unnoticed.

        NPX built-ins keep the prefix test: their ids all start `builtin_`.
        """
        if server_id.startswith("builtin_"):
            return True
        from src.builtin_mcp import _BUILTIN_SERVERS
        return server_id in _BUILTIN_SERVERS

    def reaches_model_channels(self, server_id: str) -> bool:
        """Whether this server's tools are shown to the model under their
        qualified `mcp__{server_id}__{tool_name}` names.

        `B1355` (agent:`fx11-reach`), `Law 7`. `is_builtin`'s own docstring
        above says what this answers and why it matters — *"saying `True` here
        **mutes a server**"* — and the predicate that does the muting,
        `is_builtin(id) and id != "builtin_browser"`, was written out at three
        sites in this file. (`TaskScheduler._execute_checkin` is a fourth reader of
        the same question and deliberately a **different** rule — check-in
        discovery looks for servers a person registered, so it skips
        `builtin_browser` too; it is read and left alone rather than folded in
        here.) A fourth place in `src/agent_loop.py` then asked a *different*
        question and got a different answer: `src/agent_loop._suite_mcp_tools` builds the turn's
        MCP candidate list from `get_all_tools`, which keeps every server, while
        the two channels (`get_all_openai_schemas` and
        `get_tool_descriptions_for_prompt`) both skip the Python built-ins.

        Measured on `747cda6` with a real stdio server registered under the
        built-in id `rag`: `_suite_mcp_tools` returned both of its qualified
        names, the schema channel returned **none** of them, the prompt block
        named **none** of them, and the cost map — which comes from the schema
        call — was **empty**, so they were offered for free and callable on
        nothing. The same holds on a normal boot for `mcp__email__*`,
        `mcp__rag__*` and `mcp__image_gen__*`, and for any server an operator
        registers under one of those ids, which is the hazard `is_builtin`
        already warns about.

        The three Python built-ins are not muted arbitrarily: their tools reach
        the model under their **bare** names (`manage_rag`, `generate_image`,
        the 16 built-in email tool names), which have their own schemas and
        prompt sections. So this returns False for them and the capability is
        unchanged — it is the duplicate qualified spelling that no channel ever
        carried. `builtin_browser` is the one built-in an operator can see as a
        server, and it keeps both channels.

        `FORBIDDEN.md` Part 1: the `mcp__{server_id}__{tool_name}` shape and the
        five built-in server ids are read here and never rewritten.
        """
        return not (self.is_builtin(server_id) and server_id != "builtin_browser")

    def tool_descriptions_changed(self) -> None:
        """An operator rewrote what the model is told about a tool (`P8-48`).

        Moves `_generation`, which two caches key on: the prompt block
        (`get_tool_descriptions_for_prompt`) and the tool index, which
        re-embeds the MCP tools when it sees the counter move
        (`src/tool_index.py`). Without this a saved description would sit
        behind both until something unrelated reconnected a server. Called only
        when a description changed — a read-only answer alters no text the
        model reads, and a re-embed of every tool is not free.
        """
        self._generation += 1

    def get_server_status(self, server_id: str) -> Dict:
        """Get connection status for a server."""
        return self._connections.get(server_id, {"status": "disconnected"})

    def get_all_statuses(self) -> Dict[str, Dict]:
        """Get connection statuses for all servers."""
        return dict(self._connections)

    _cached_prompt_desc = None
    _cached_prompt_desc_key = None

    def get_tool_descriptions_for_prompt(
        self,
        disabled_map: Optional[Dict[str, set]] = None,
        channel: str = "both",
        only: Optional[Iterable[str]] = None,
    ) -> str:
        """Generate text describing MCP tools for the agent system prompt. Cached.

        `only` (`B2142`): the qualified names this turn offers. The block named
        every MCP tool on every turn, also the ones the turn's set held back,
        which it could not call; with `only` it names the offered ones (and
        still the servers not answering). `None` is every tool.

        `channel` is how THIS turn can reach these tools, and it is a parameter
        because the manager cannot know (`B1304`). The first line used to read
        *"These tools are called via native function calling"* on every turn,
        including the turns that carry no `tools` array at all — a local
        OpenAI-compatible endpoint left on Auto, which is every one of them
        until an admin opens the Settings row. Measured on this tree, that turn
        got this block, naming every MCP tool, and `tools_sent=0`: the prompt
        named the tools and then named the one channel the request had shut.
        `fenced` and `both` say what the turn can actually do.

        A `native` turn is not told twice. Its request already carries every
        offered tool as a schema: the name, the arguments, and a description
        that opens with the server and the account it is signed in to. So the
        block says only what a schema cannot, the server's own instructions
        and which servers are down, and is empty where there is neither. The
        other two channels keep a line for each tool, because there the text
        may be all the model reads.
        """
        cache_key = (
            frozenset((k, frozenset(v)) for k, v in (disabled_map or {}).items()),
            len(self._tools),
            self._generation,
            channel,
            None if only is None else frozenset(str(n) for n in only),
        )
        if self._cached_prompt_desc is not None and self._cached_prompt_desc_key == cache_key:
            return self._cached_prompt_desc
        # `P8-48` (re-cut). This passed `overrides={}` — "a cost with no
        # reader" while an override could only say read/write, which this text
        # does not print. It now has a reader: `description` here is
        # `description_verdict`'s, and a prompt block still carrying the
        # server's words while the function schema carries the operator's would
        # tell the model two things about one tool in one turn. So the
        # overrides are loaded — on a cache MISS only; a hit returns above
        # without opening a session. The cache stays correct because the route
        # that writes a description moves `_generation`
        # (`tool_descriptions_changed`), which is in the key.
        tools = self.get_all_tools(disabled_map)
        # `B1307`. A server registered and NOT answering used to be invisible
        # here and everywhere else the model or the person could see. Measured
        # on this tree: a stdio server whose command exits at once registers
        # with `status: "error", error: "Connection closed"`, contributes no
        # tools, and the turn that asks for it carries not one word about it —
        # the model says it has no such tool and the person is told nothing.
        # That is the shape `D-2026-10-07-02` rules out for a model endpoint
        # ("says it is not answering instead of offering what it once
        # listed"), and the same answer belongs here.
        down = self._servers_not_answering()
        if not tools and not down:
            return ""

        _how = {
            "native": "These tools are called via native function calling",
            "fenced": (
                "Call one by writing a fenced code block with the tool's full "
                "name as the language tag and its JSON arguments as the body"
            ),
            "both": (
                "Call one with a native function call, or with a fenced code "
                "block whose language tag is the tool's full name and whose "
                "body is its JSON arguments — this turn accepts either"
            ),
        }.get(channel, "These tools are called via native function calling")
        lines = [f"\n\nYou also have access to external MCP tool servers. {_how}:"]
        by_server = {}
        for t in tools:
            # Skip builtin Python servers — they're already in the agent prompt
            # But include NPX-based builtins (like browser) which aren't hardcoded
            # (same rule as the schemas above: `reaches_model_channels`.)
            if not self.reaches_model_channels(t["server_id"]):
                continue
            if t.get("is_disabled"):
                continue
            if only is not None and t.get("qualified_name") not in cache_key[-1]:
                continue
            sn = t["server_name"]
            if sn not in by_server:
                by_server[sn] = []
            by_server[sn].append(t)

        if channel == "native":
            by_server = {
                name: served for name, served in by_server.items()
                if self._connections.get(served[0]["server_id"], {}).get("instructions")}
        if not by_server and not down:
            return ""

        for server_name, server_tools in by_server.items():
            # Include identity (e.g. email address) if available
            sid = server_tools[0]["server_id"] if server_tools else ""
            identity = self._connections.get(sid, {}).get("identity", "")
            label = f"{server_name} ({identity})" if identity else server_name
            lines.append(f"\n**{label}:**")
            # `P8-38`. `instructions` is the one field of the initialize
            # handshake the MCP spec writes for the model rather than for the
            # client: the server's own prose on how its tools are meant to be
            # used together. It was discarded at the connect site, so the model
            # had the tool list and never the note that came with it.
            server_instructions = self._connections.get(sid, {}).get("instructions")
            if server_instructions:
                one_line = re.sub(r"\s+", " ", server_instructions).strip()
                if len(one_line) > _MCP_PROMPT_INSTRUCTIONS_MAX:
                    one_line = one_line[:_MCP_PROMPT_INSTRUCTIONS_MAX - 1].rstrip() + "…"
                lines.append(f"  (server instructions: {one_line})")
            for t in (() if channel == "native" else server_tools):
                # Truncate long descriptions
                desc = t['description'][:120] + '...' if len(t['description']) > 120 else t['description']
                # Include the tool's declared inputs so the model calls it with
                # real argument names instead of guessing from the description
                # alone (issue #2509).
                args_hint = _format_mcp_params(t.get("input_schema"))
                lines.append(f"  - {t['qualified_name']}: {desc}{args_hint}")

        if down:
            lines.append(
                "\nRegistered MCP servers that are NOT answering right now — "
                "their tools cannot be called this turn. If the user asks for "
                "one, say in one sentence that the server is not running and "
                "name it; do not say the capability does not exist, and do not "
                "substitute a shell command for it:"
            )
            for name, reason in down:
                lines.append(f"  - {name}: {reason}")

        result = "\n".join(lines)
        self._cached_prompt_desc = result
        self._cached_prompt_desc_key = cache_key
        return result

    def servers_not_answering(self) -> list:
        """`[(server_name, reason)]` for every registered server that is not
        answering — `_servers_not_answering`, the one reader, for a caller
        outside this class. `B1326`: the chat's own line about a down server
        (`agent_loop._mcp_unavailable_note`) reads the same list the model's
        prompt block does, so the person and the model are told one thing."""
        return self._servers_not_answering()

    def _servers_not_answering(self) -> list:
        """`[(server_name, reason)]` for every registered server with no tools.

        `B1380`. Read by the prompt block above, so one answer to "which
        servers are down" reaches the model (`Law 7`); the person's half is
        `GET /api/mcp/servers`, which carries the same statuses untruncated.
        Built-in Python servers are excluded for the same reason they are
        excluded from the schemas and from the block: they are not a thing an
        operator registered, and `builtin_browser` is the one that is.

        **The reason is one bounded line.** `B1380` (fx10-channel), `Law 17`:
        it is the server's own error text, it goes into the system prompt one
        line per server, and a server that cannot connect must not be able to
        take extra lines or extra window by failing loudly — the
        `@playwright/mcp` message alone carries two blank lines and a shell
        command, which would have broken the one-line-per-server shape this
        block promises. Whitespace is collapsed and the text is cut at
        `_MCP_PROMPT_DOWN_REASON_MAX`, exactly as the handshake's own
        `instructions` already are.
        """
        out = []
        for server_id, conn in (self._connections or {}).items():
            if not self.reaches_model_channels(server_id):
                continue
            status = str((conn or {}).get("status") or "")
            if status == "connected" and self._tools.get(server_id):
                continue
            if status in ("connecting", "needs_auth", "needs_oauth"):
                reason = {
                    "connecting": "still starting up",
                    "needs_auth": "waiting for you to authorise it",
                    "needs_oauth": "waiting for you to authorise it",
                }[status]
            else:
                reason = str((conn or {}).get("error") or "").strip() or (
                    "not connected" if status != "connected" else "connected but serving no tools")
            reason = re.sub(r"\s+", " ", reason).strip()
            if len(reason) > _MCP_PROMPT_DOWN_REASON_MAX:
                reason = reason[:_MCP_PROMPT_DOWN_REASON_MAX - 1].rstrip() + "…"
            # The name is the operator's own word, not a hostile input, so it
            # is only collapsed and given a generous ceiling — enough for any
            # name a person types, short of a line that is really a payload.
            name = re.sub(r"\s+", " ", str((conn or {}).get("name") or server_id)).strip()
            out.append((name[:_MCP_TOKEN_MAX * 2], reason))
        return sorted(out)

    # No person-facing sentence is built here on purpose. `GET /api/mcp/servers`
    # already answers "which of my servers is down" with the status and the
    # server's own error, and the Settings panel already shows it, so a second
    # phrasing of the same fact is a second thing to go stale (`Law 7`). What
    # was missing was the model's half — this turn's prompt — and the sentence
    # a person reads *in the chat they are in* while nobody is looking at
    # Settings. The first is the block above; the second needs a chat surface
    # and is filed as its own row rather than half-wired here (`Law 13`).
