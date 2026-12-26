# SPDX-License-Identifier: AGPL-3.0-or-later
# routes/mcp_routes.py
"""MCP (Model Context Protocol) server management routes."""
import asyncio
import json
import os
import time
import urllib.parse
import html
from pathlib import Path
from typing import Optional
from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, HTMLResponse
import logging
import httpx

from core.database import McpServer, SessionLocal
from core.middleware import require_admin
from src import audit_context
from src.constants import DATA_DIR, MCP_OAUTH_DIR
from src.mcp_manager import (
    McpManager,
    MCP_CALL_TIMEOUT_MAX_SECONDS,
    MCP_TOOL_DESCRIPTION_MAX,
    MCP_TOOL_OVERRIDE_NAME_MAX,
    clean_tool_description,
    dropped_disabled_tools,
    dropped_tool_choices_sentence,
    dropped_tool_overrides,
    load_disabled_map,
    new_mcp_server_id,
    normalize_tool_overrides,
    resolve_mcp_call_timeout,
    tool_override_name,
)
from src.env_flags import request_flag
from src import paced_http  # `B1014`: NO_PROXY ranges, read for every client

logger = logging.getLogger(__name__)




def _server_fields(row) -> dict:
    """`B1223`. What the routes use of an `McpServer` row, read while its
    session is open, so the row can be read in a worker thread and used on the
    event loop."""
    return {"name": row.name, "transport": row.transport, "command": row.command, "args": row.args,
            "env": row.env, "url": row.url, "disabled_tools": row.disabled_tools,
            "tool_overrides": row.tool_overrides}


def _server_row(server_id: str) -> dict:
    """One server's row, in a session of its own, or a 404 (`B1223`)."""
    db = SessionLocal()
    try:
        row = db.query(McpServer).filter(McpServer.id == server_id).first()
        if not row:
            raise HTTPException(404, "Server not found")
        return _server_fields(row)
    finally:
        db.close()

def _mcp_oauth_base_dir() -> Path:
    """Directory that may contain OAuth files managed by Pantheon."""
    return Path(MCP_OAUTH_DIR).resolve(strict=False)


def _resolve_mcp_oauth_path(raw_path, field_name: str) -> str:
    """Resolve an MCP OAuth path and keep it under DATA_DIR/mcp_oauth."""
    raw = str(raw_path or "").strip()
    if not raw:
        return ""

    base = _mcp_oauth_base_dir()
    path = Path(os.path.expanduser(raw))
    if not path.is_absolute():
        path = base / path
    resolved = path.resolve(strict=False)

    try:
        resolved.relative_to(base)
    except ValueError as exc:
        raise HTTPException(
            400,
            f"Invalid OAuth {field_name}: path must stay under {base}",
        ) from exc
    return str(resolved)


def _sanitize_mcp_oauth_config(oauth_cfg):
    """Return an OAuth config copy with file paths confined to mcp_oauth."""
    if not oauth_cfg:
        return oauth_cfg
    if not isinstance(oauth_cfg, dict):
        return {}
    sanitized = dict(oauth_cfg)
    for field_name in ("keys_file", "token_file"):
        if sanitized.get(field_name):
            sanitized[field_name] = _resolve_mcp_oauth_path(
                sanitized[field_name],
                field_name,
            )
    return sanitized


def _mcp_oauth_token_missing(oauth_cfg, *, strict: bool = True) -> bool:
    """Check token existence without letting legacy bad paths break listing."""
    if not isinstance(oauth_cfg, dict):
        return False
    try:
        token_file = _resolve_mcp_oauth_path(oauth_cfg.get("token_file", ""), "token_file")
    except HTTPException:
        if strict:
            raise
        logger.warning("Ignoring MCP OAuth config with unsafe token_file")
        return True
    return bool(token_file and not os.path.exists(token_file))


def _apply_mcp_oauth_env(env: dict, oauth_cfg) -> None:
    """Pass sanitized Gmail package paths to MCP servers that honor them."""
    if not oauth_cfg or not isinstance(env, dict):
        return
    keys_file = oauth_cfg.get("keys_file")
    token_file = oauth_cfg.get("token_file")
    if keys_file:
        env["GMAIL_OAUTH_PATH"] = keys_file
    if token_file:
        env["GMAIL_CREDENTIALS_PATH"] = token_file


# Parse JSON fields. **None of these three is defaulted on a parse failure**,
# and that is the whole point: an unparseable value here is discarded
# downstream and the server is saved anyway, so what the operator gets back is
# *added* and what they have is a server that cannot work. Each failure then
# presents as something else — an empty argv reads as the package being broken,
# an empty env reads as a bad token, a dropped OAuth config reads as the
# provider refusing.
#
# `args` is upstream's `#6215` (`9d5c0319`), taken as a fix per
# `D-2026-09-12-01`. **The other two are the same defect one and four lines
# below it** — upstream fixed the one its issue named and left its neighbours,
# which is `Law 13` in miniature.
#
# `P8-35` lifted this out of `add_server`'s body. It was a closure; the update
# endpoint needs exactly the same rule on exactly the same three fields, and a
# second copy of it is the shape `Law 13` names. One function for both endpoints,
# one set of messages an operator can learn once.
#
# `B865`. This checked the CONTAINER and nothing inside it. Driven before the
# fix: `POST /api/mcp/servers` with `env={"PORT": 3000}` stored the row, then
# failed the connect, and what the operator was shown as *this server's
# connection error* was pydantic's internal validation message for
# `StdioServerParameters` — `env.PORT / Input should be a valid string
# [type=string_type, input_value=3000, input_type=int]` — ending in a link to
# pydantic's documentation. Three things wrong with that: it is a library's
# words, not the product's; it names a class the operator has never heard of;
# and it arrives *after* the row is saved, so the form appears to have worked.
# The entry rule now runs beside the container rule, before anything is
# stored, and it is `src/mcp_manager.validate_mcp_launch_fields` — the same
# rule `McpManager.connect_server` enforces, so the route and the spawn cannot
# disagree (`Law 13`).
def _parsed_json_field(raw, label, kind, example):
    if not raw:
        return [] if kind is list else {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        raise HTTPException(400, f"{label} must be valid JSON, e.g. {example}")
    if not isinstance(value, kind):
        word = "array" if kind is list else "object"
        raise HTTPException(400, f"{label} must be a JSON {word}, e.g. {example}")
    from src.mcp_manager import validate_mcp_args, validate_mcp_env
    bad = validate_mcp_args(value) if kind is list else validate_mcp_env(value)
    if bad:
        raise HTTPException(400, f"{bad} (e.g. {example})")
    return value


def _launcher_verdict(command: str) -> str:
    """`found` or `missing`: can this machine start `command` at all? `P8-45`.

    A bare name is looked up the way the spawn will look it up — on `PATH`,
    through `which_tool`, which also tries Windows' `.cmd`/`.exe` shims (`npx`
    is `npx.cmd` there). A command with a path in it is checked where it
    points. Reads the filesystem and nothing else; nothing is run.
    """
    from core.platform_compat import which_tool

    cmd = (command or "").strip()
    if not cmd:
        return "missing"
    if os.sep in cmd or (os.altsep and os.altsep in cmd):
        return "found" if os.path.isfile(cmd) and os.access(cmd, os.X_OK) else "missing"
    return "found" if which_tool(cmd) else "missing"


def _safe_token(value) -> str:
    """Bound an untrusted name before it goes into an error message.

    Tool names come from a third-party server. `src/mcp_manager.py` already
    owns this rule for the prompt hint, and reusing it keeps one definition of
    "safe to splice" rather than a second, differently-shaped one (`Law 14`).
    """
    from src.mcp_manager import _sanitize_schema_token
    return _sanitize_schema_token(value)


def _mcp_oauth_redirect_uri() -> str:
    """Shared callback URL for legacy Google and generic MCP OAuth flows."""
    from src.mcp_oauth import REDIRECT_URI
    return REDIRECT_URI


def _is_legacy_google_flow(server_id: str) -> bool:
    """`B1829`. Whether *server_id* names a server with a Google OAuth config.

    The paste-back form (`oauth_exchange`) finishes that sign-in itself, with
    the server named in its own path, whatever state the pasted URL carries;
    a server without one signs in through the pending registry, so a paste
    the registry no longer holds is a sign-in Pantheon has stopped waiting
    for. (The callback names a Google server only by `B1956`'s signed state.)
    It reads the database, so it is called in a worker thread.
    """
    if not server_id:
        return False
    db = SessionLocal()
    try:
        srv = db.query(McpServer).filter(McpServer.id == server_id).first()
        return bool(srv and srv.oauth_config)
    finally:
        db.close()


#: `B1829`. The pages an unfinished sign-in gets instead of a 422 or a
#: "Server not found.", each saying what happened and what to do (`Law 15`).
_OAUTH_EXPIRED = (
    "Authorization Expired",
    "Pantheon is no longer waiting for this sign-in: it took too long, it was "
    "already finished, or Pantheon restarted since it began. Press Reconnect on "
    "the server in Settings and try again.")
_OAUTH_NO_STATE = (
    "No OAuth state parameter found in the callback URL, so Pantheon cannot tell "
    "which sign-in it finishes. Make sure you copied the full URL from your browser, "
    "or start the sign-in again from the server in Settings.")
_OAUTH_NO_CODE = (
    "No authorization code came back with this sign-in. If you declined access, "
    "start the sign-in again from the server in Settings.")


def setup_mcp_routes(mcp_manager: McpManager):
    """Setup MCP routes with the provided manager."""
    # B53. This `APIRouter` used to be a module global, decorated by this
    # function and returned. Calling the function twice therefore registered
    # every route twice on one router, and FastAPI dispatches to the first
    # match — so the second call's handlers, and the manager they close over,
    # were silently ignored while the call appeared to succeed. Production
    # calls it once, so nothing was broken; two test files that each build a
    # router were not, and the suite's green depended on which ran first.
    router = APIRouter(prefix="/api/mcp", tags=["mcp"])


    @router.get("/servers")
    def list_servers(request: Request):
        """List all configured MCP servers with connection status."""
        require_admin(request)
        db = SessionLocal()
        try:
            servers = db.query(McpServer).all()
            result = []
            for srv in servers:
                status = mcp_manager.get_server_status(srv.id)
                oauth_cfg = json.loads(srv.oauth_config) if srv.oauth_config else None
                needs_oauth = False
                if oauth_cfg:
                    needs_oauth = _mcp_oauth_token_missing(oauth_cfg, strict=False)
                disabled_list = json.loads(srv.disabled_tools) if srv.disabled_tools else []
                total_tools = status.get("tool_count", 0)
                result.append({
                    "id": srv.id,
                    "name": srv.name,
                    "transport": srv.transport,
                    "command": srv.command,
                    "args": json.loads(srv.args) if srv.args else [],
                    "env": json.loads(srv.env) if srv.env else {},
                    "url": srv.url,
                    "is_enabled": srv.is_enabled,
                    "status": status.get("status", "disconnected"),
                    "tool_count": total_tools,
                    "disabled_tool_count": len(disabled_list),
                    "enabled_tool_count": max(0, total_tools - len(disabled_list)),
                    "error": status.get("error"),
                    "auth_url": status.get("auth_url"),
                    "has_oauth": oauth_cfg is not None,
                    "needs_oauth": needs_oauth,
                    # `P8-38`. What the server said about itself during the
                    # initialize handshake, which used to be awaited and
                    # thrown away at all three connect sites. `name` above is
                    # the label the operator typed; `server_name` /
                    # `server_version` are what the software on the other end
                    # calls itself, and `instructions` is the prose it wrote
                    # for whatever client connects. All absent when the server
                    # is not connected, or when it advertised nothing.
                    "server_name": status.get("server_name"),
                    "server_version": status.get("server_version"),
                    "server_title": status.get("server_title"),
                    "protocol_version": status.get("protocol_version"),
                    "capabilities": status.get("capabilities"),
                    "instructions": status.get("instructions"),
                })
            return result
        finally:
            db.close()

    @router.post("/servers")
    async def add_server(
        request: Request,
        name: str = Form(...),
        transport: str = Form("stdio"),
        command: str = Form(None),
        args: str = Form("[]"),
        env: str = Form("{}"),
        url: str = Form(None),
        oauth_file: str = Form(None),
        oauth_config: str = Form(None),
    ):
        """Add a new MCP server config and attempt connection. Admin-only:
        registering a stdio server is equivalent to executing arbitrary
        binaries on the host."""
        require_admin(request)
        # `B870` — one mint, in `src/mcp_manager.py` beside the id rule.
        server_id = await asyncio.to_thread(new_mcp_server_id)

        # Validate
        if transport == "stdio" and not command:
            raise HTTPException(400, "command is required for stdio transport")
        if transport == "sse" and not url:
            raise HTTPException(400, "url is required for SSE transport")
        if transport == "http" and not url:
            raise HTTPException(400, "url is required for HTTP transport")

        # Valid JSON of the wrong shape is the case a client-side `JSON.parse`
        # guard cannot catch: `args=5` parses, reaches
        # `StdioServerParameters(args=5)`, and 500s inside the error formatter.
        parsed_args = _parsed_json_field(args, "args", list, '["-y", "pkg"]')
        parsed_env = _parsed_json_field(env, "env", dict, '{"API_KEY": "..."}')

        # Parse OAuth config
        parsed_oauth_config = None
        if oauth_config:
            # Was `except json.JSONDecodeError: pass`, which saved the server
            # with **no** OAuth config at all — so the next connection attempt
            # failed as an authorization problem at the provider rather than as
            # the typo it was. `_sanitize_mcp_oauth_config` still decides what
            # inside the object is allowed; this only decides that there is an
            # object.
            try:
                parsed_oauth_config = _sanitize_mcp_oauth_config(json.loads(oauth_config))
            except json.JSONDecodeError:
                raise HTTPException(400, "oauth_config must be valid JSON")
        _apply_mcp_oauth_env(parsed_env, parsed_oauth_config)

        # Write OAuth credentials file if provided (for Google MCP servers)
        logger.info(f"MCP add_server: oauth_file={oauth_file!r}")
        if oauth_file:
            try:
                oauth_data = json.loads(oauth_file)
                oauth_dir = _resolve_mcp_oauth_path(oauth_data.get("dir", ""), "dir")
                oauth_filename = oauth_data.get("filename", "")
                client_id = oauth_data.get("client_id", "")
                client_secret = oauth_data.get("client_secret", "")
                if oauth_dir and oauth_filename and client_id and client_secret:
                    filepath = _resolve_mcp_oauth_path(
                        Path(oauth_dir) / str(oauth_filename),
                        "filename",
                    )
                    os.makedirs(os.path.dirname(filepath), exist_ok=True)
                    creds = {
                        "installed": {
                            "client_id": client_id,
                            "client_secret": client_secret,
                            "redirect_uris": ["http://localhost"],
                            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                            "token_uri": "https://accounts.google.com/o/oauth2/token",
                        }
                    }
                    with open(filepath, "w", encoding="utf-8") as f:
                        json.dump(creds, f, indent=2)
                    logger.info(f"Wrote OAuth credentials to {filepath}")
                    parsed_env.pop("GOOGLE_CLIENT_ID", None)
                    parsed_env.pop("GOOGLE_CLIENT_SECRET", None)
            except (json.JSONDecodeError, OSError) as e:
                logger.warning(f"Failed to write OAuth file: {e}")

        # Save to DB
        def _write():
            db = SessionLocal()
            try:
                srv = McpServer(
                    id=server_id,
                    name=name,
                    transport=transport,
                    command=command,
                    args=json.dumps(parsed_args),
                    env=json.dumps(parsed_env),
                    url=url,
                    is_enabled=True,
                    oauth_config=json.dumps(parsed_oauth_config) if parsed_oauth_config else None,
                )
                db.add(srv)
                db.commit()
            finally:
                db.close()
        # `B1223`: the server's row is written off the event loop; connecting it is the loop's.
        await asyncio.to_thread(_write)
        audit_context.about(server_id=server_id, transport=transport)   # `B2745`

        # Check if OAuth token already exists — skip connection attempt if not
        needs_oauth = False
        if parsed_oauth_config:
            needs_oauth = _mcp_oauth_token_missing(parsed_oauth_config)

        connected = False
        if not needs_oauth:
            connected = await mcp_manager.connect_server(
                server_id=server_id,
                name=name,
                transport=transport,
                command=command,
                args=parsed_args,
                env=parsed_env,
                url=url,
            )

        status = mcp_manager.get_server_status(server_id)
        needs_auth = status.get("status") == "needs_auth"
        return {
            "id": server_id,
            "name": name,
            "connected": connected,
            "status": "needs_oauth" if needs_oauth else status.get("status", "disconnected"),
            "tool_count": status.get("tool_count", 0),
            "error": "OAuth authorization required" if needs_oauth else status.get("error"),
            "needs_oauth": needs_oauth,
            "needs_auth": needs_auth,
            "auth_url": status.get("auth_url"),
        }

    @router.post("/check")
    async def check_registration(request: Request):
        """What this install would make of a stdio registration, before one is made.

        `P8-45`. The Settings form's "Start from" picker asks this the moment a
        preset is chosen, so a person learns before typing a token whether the
        server can start here at all. Body: `{"command", "args", "env"}`.
        Registers nothing, starts nothing, stores nothing.

        Two answers, each an enum and never a boolean (`Law 10`):

        * `launcher` — `found` / `missing`: is `command` on this machine? The
          refusal that actually bites on the form's path is a spawn that
          cannot find `npx`, and it used to arrive as a connection error after
          the row was saved.
        * `assistant` — `accepted` / `refused`, with the rule's own `reason`:
          would `manage_mcp` register this? Asked of `_validate_mcp_command`
          itself, the one rule, as `P8-47`'s `refusal_on_the_agent_path` asks
          it — not a copy (`Law 13`), so an operator's
          `PANTHEON_MCP_ALLOWED_COMMANDS` moves this answer with it.
          `FORBIDDEN.md` Part 2's command/arg/env validation is read here and
          not touched.

        What it deliberately does not answer is whether `POST /servers` would
        take it: that route has no command rule — it is the administrator's
        door, and `P8-47` pins that it accepts what the agent path refuses —
        and its own refusals (argument and variable types) reach the form on
        Save, on the field they are about. `require_admin`, like every route
        here: whether a binary exists on the host is the host's business.
        """
        require_admin(request)
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(
                400, 'body must be JSON, e.g. {"command": "npx", "args": ["-y", "pkg"], "env": {}}'
            )
        if not isinstance(body, dict):
            raise HTTPException(400, 'body must be a JSON object, e.g. {"command": "npx"}')
        command = body.get("command")
        if not isinstance(command, str) or not command.strip():
            raise HTTPException(400, "command is required and must be text")
        command = command.strip()
        args = body.get("args", [])
        env = body.get("env", {})

        from src.agent_tools.admin_tools import _validate_mcp_command
        reason = _validate_mcp_command(command, args if args is not None else [], env or {})
        return {
            "command": command,
            "launcher": {"verdict": _launcher_verdict(command)},
            "assistant": {
                "verdict": "refused" if reason else "accepted",
                "reason": reason,
            },
        }

    # ── `P22-22`: build an MCP server in your workstation ───────────────────
    #
    # Six routes, all spelled in `static/js/settings/mcpBuild.js` (`B596`), all
    # the caller's own: `require_user` (a bearer API token is refused) and then
    # `workstation_for(owner)` inside every `workstation_mcp` call — the
    # admin's switch, the address and `can_use_workstation`, asked exactly as
    # the agent's workstation tools ask them, with the same sentences. The
    # work happens in the caller's own workstation account; there is no
    # parameter naming whose.
    #
    # **None of them writes an `McpServer` row.** Registering is `POST
    # /servers` above, `require_admin`, the one door (`D-2026-09-27-01`); the
    # browser fills that route's form with `registration`. `FORBIDDEN.md` Part
    # 2's command/arg/env validation is read (`agent_refusal`) and not touched.

    _SCAFFOLD_BODY_MAX = 1024 * 1024

    async def _scaffold_body(request: Request) -> dict:
        raw = await request.body()
        if len(raw) > _SCAFFOLD_BODY_MAX:
            raise HTTPException(413, "That is more than a server's source; nothing was saved.")
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            raise HTTPException(400, 'The body is JSON, e.g. {"name": "weather", "tools": ["get_forecast"]}')
        if not isinstance(body, dict):
            raise HTTPException(400, "The body is a JSON object.")
        return body

    def _scaffold_owner(request: Request):
        from src.auth_helpers import require_user
        return require_user(request), getattr(request.app.state, "auth_manager", None)

    async def _scaffold_call(work):
        from routes.workstation_routes import _http_error
        from src.workstation_client import WorkstationError
        from src.workstation_mcp import BuildError
        try:
            return await work
        except BuildError as exc:
            raise HTTPException(400, str(exc))
        except WorkstationError as exc:
            raise _http_error(exc)

    @router.get("/scaffold")
    async def scaffold_list(request: Request):
        """The servers in the caller's `~/mcp-servers/`, and whether they may
        build one — `{servers, workstation: {available, why}}`. Nothing is
        started; `checked` is the last check's word (`works`, `broken`,
        `changed`, `never`)."""
        from src import workstation_mcp as wm
        from src.workstation_client import WorkstationError
        owner, auth = _scaffold_owner(request)
        why = wm.workstation_why(owner, auth_manager=auth)
        if why:
            return {"servers": [], "workstation": {"available": False, "why": why}}
        try:
            servers = await wm.ws_list(owner, auth_manager=auth)
        except WorkstationError as exc:
            return {"servers": [], "workstation": {"available": False, "why": exc.message}}
        # B1130: a server this person sent that waits for an admin says so.
        sent = wm.sent_mine(owner)
        for entry in servers:
            mine = sent.get(entry["name"])
            entry["sent"] = {"id": mine["id"], "at": mine["sent_at"]} if mine else None
        return {"servers": servers, "workstation": {"available": True, "why": None}}

    @router.post("/scaffold")
    async def scaffold_create(request: Request):
        """Make one in the caller's workstation, then start it once to prove
        it runs. `{name, tools[], description}` → `{name, tools, check,
        registration, agent_refusal}`. Never overwrites."""
        from src import workstation_mcp as wm
        from src.workstation_client import WorkstationError
        owner, auth = _scaffold_owner(request)
        body = await _scaffold_body(request)
        tools = body.get("tools")
        if tools is not None and not isinstance(tools, list):
            raise HTTPException(400, 'tools is a list of names, e.g. ["get_forecast"]')
        made = await _scaffold_call(wm.ws_create(owner, body.get("name"), tools,
                                                 body.get("description") or "", auth_manager=auth))
        try:
            check = await wm.ws_verify(owner, made["name"], auth_manager=auth)
        except WorkstationError as exc:
            check = {"started": False, "tools": [], "error": exc.message, "offers": [], "stderr": ""}
        return {"name": made["name"], "tools": made["tools"], "description": made["description"],
                "check": check, "registration": made["registration"],
                "agent_refusal": made["agent_refusal"]}

    # `integrate-e` (the integrator's call on `B1129`): a
    # registration pins the code (`workstation_mcp.PIN_FLAG`), and once a
    # server is registered only a person changes its code here — the
    # assistant's `app_api` loopback is refused (a bearer token already is,
    # `require_user`). A person's change is the dev loop and is allowed; the
    # relay then runs nothing until an admin registers it again.
    ONLY_A_PERSON_EDITS_REGISTERED = (
        "This server is registered, so only you can change its code, from the Workbench — not an "
        "API token and not your assistant. An admin then registers it again before it runs.")
    REGISTERED_NO, REGISTERED_CURRENT, REGISTERED_CHANGED = "no", "current", "changed"

    def _registered_rows(owner, name):
        from src import workstation_mcp as wm
        db = SessionLocal()
        try:
            return wm.registered_as(db.query(McpServer).all(), owner, name)
        finally:
            db.close()

    @router.get("/scaffold/{name}")
    async def scaffold_read(name: str, request: Request):
        """`server.py` as it is now, what an admin registers it with (pinned to
        this code's fingerprint), and whether it is registered: `registered`
        is `no`, `current` (a registration pins this code) or `changed` (it is
        registered, with other code — it does not run until registered again)."""
        from src import workstation_mcp as wm
        owner, auth = _scaffold_owner(request)
        source = await _scaffold_call(wm.ws_read_source(owner, name, auth_manager=auth))
        pin = await _scaffold_call(wm.ws_fingerprint(owner, name, auth_manager=auth))
        registration = wm.ws_registration(owner, name, pin)  # the name passed the read's rule
        rows = _registered_rows(owner, name)
        pins = {(wm.relay_target(r.command, json.loads(r.args or "[]")) or {}).get("pin")
                for r in rows}
        registered = (REGISTERED_NO if not rows else
                      REGISTERED_CURRENT if pin in pins else REGISTERED_CHANGED)
        # B1130: a send of this server waiting for an admin, and whether the
        # code here is still the code that was sent.
        mine = wm.sent_mine(owner).get(registration["name"])
        sent = ({"id": mine["id"], "at": mine["sent_at"], "as_sent": mine["pin"] == pin}
                if mine else None)
        return {"name": registration["name"], "source": source, "registration": registration,
                "agent_refusal": wm.agent_refusal(registration), "registered": registered,
                "sent": sent}

    @router.put("/scaffold/{name}")
    async def scaffold_write(name: str, request: Request):
        """Replace an existing server's `server.py` with `{source}`. Once it
        is registered, a person's only; the answer says so (`registered`)."""
        from src import workstation_mcp as wm
        from src.auth_helpers import request_is_a_person
        owner, auth = _scaffold_owner(request)
        body = await _scaffold_body(request)
        try:
            registered = bool(_registered_rows(owner, name))
        except wm.BuildError as exc:
            raise HTTPException(400, str(exc))
        if registered and not request_is_a_person(request):
            raise HTTPException(403, ONLY_A_PERSON_EDITS_REGISTERED)
        saved = await _scaffold_call(wm.ws_write_source(owner, name, body.get("source"),
                                                        auth_manager=auth))
        return {**saved, "registered": registered}

    @router.post("/scaffold/{name}/check")
    async def scaffold_check(name: str, request: Request):
        """Start it in the caller's workstation and list what it offers —
        `{started, tools, error}` (`verify_server`'s shape) plus `offers` and
        `stderr`."""
        from src import workstation_mcp as wm
        owner, auth = _scaffold_owner(request)
        return await _scaffold_call(wm.ws_verify(owner, name, auth_manager=auth))

    @router.post("/scaffold/{name}/try")
    async def scaffold_try(name: str, request: Request):
        """Call one tool in the caller's workstation with `{tool, arguments}`
        and hand back what it said, in `/servers/{id}/call`'s envelope."""
        from src import workstation_mcp as wm
        owner, auth = _scaffold_owner(request)
        body = await _scaffold_body(request)
        timeout = body.get("timeout", wm.CALL_TIMEOUT_S)
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool):
            timeout = wm.CALL_TIMEOUT_S
        return await _scaffold_call(wm.ws_try(owner, name, body.get("tool"), body.get("arguments"),
                                              timeout=timeout, auth_manager=auth))

    # ── B1130: a build sent to the admins ───────────────────────────────────
    #
    # A person sends their build; an admin reads the code as it was sent and
    # presses Register, which fills the Add MCP Server form — `POST /servers`
    # above, `require_admin`, stays the only way a server is registered, and
    # the build stays in its author's workstation. The send carries the
    # server's name and nothing else; what an admin is shown and what the form
    # pins come from one walk of the folder (`workstation_mcp`, "sent for
    # registration", which names the adversary). The admin's routes are not
    # under `/scaffold/`: a person may call a server `sent`, and
    # `/scaffold/{name}` would answer for it.
    #
    # All four are a person's, at the screen (`request_is_a_person`). The
    # agent's loopback carries the internal-tool token, which `require_admin`
    # accepts outright whoever's assistant it is — so without this, any
    # person's assistant (`app_api`) could list everyone's sends, read their
    # code, and take them off the list; and a send would be a request in the
    # person's name that the person never made. A bearer token is refused
    # before this (`require_user`).
    ONLY_A_PERSON_SENDS = (
        "Only you send a server to the admins, from Build an MCP server — not an API token and "
        "not your assistant: an admin reads a send as your request to run your code for everyone.")
    from src.workbench_rooms import INTEGRATIONS_PLACE
    ONLY_A_PERSON_REVIEWS = (
        "What people sent for registration is read, registered and taken off the list by a person, "
        f"in {INTEGRATIONS_PLACE} — not by an API token or an assistant: it is other people's code.")

    def _a_person_only(request: Request, sentence: str) -> None:
        from src.auth_helpers import request_is_a_person
        if not request_is_a_person(request):
            raise HTTPException(403, sentence)

    @router.post("/scaffold/{name}/send")
    async def scaffold_send(name: str, request: Request):
        """Send the caller's server to the admins → `{sent}`. A person's only;
        registers nothing."""
        from src import workstation_mcp as wm
        owner, auth = _scaffold_owner(request)
        _a_person_only(request, ONLY_A_PERSON_SENDS)
        return {"sent": await _scaffold_call(wm.ws_send(owner, name, auth_manager=auth))}

    @router.get("/builds-sent")
    def builds_sent(request: Request):
        """What waits for an admin, newest first — `{sent: [...]}`, each with
        the admin route's fields pinned to the code that was sent
        (`registration`); a build registered with the very code that was sent
        has left the list."""
        require_admin(request)
        _a_person_only(request, ONLY_A_PERSON_REVIEWS)
        from src import workstation_mcp as wm
        db = SessionLocal()
        try:
            rows = db.query(McpServer).all()
        finally:
            db.close()
        return {"sent": wm.sent_waiting(rows)}

    @router.get("/builds-sent/{sent_id}")
    async def build_sent(sent_id: str, request: Request):
        """One, as an admin reviews it: every file as it was sent, the admin
        route's fields pinned to exactly that code (`registration`), and
        whether the author's copy is still it (`now`: `as_sent`, `changed`,
        `unknown`)."""
        require_admin(request)
        _a_person_only(request, ONLY_A_PERSON_REVIEWS)
        from src import workstation_mcp as wm
        try:
            return await wm.sent_for_admin(
                sent_id, auth_manager=getattr(request.app.state, "auth_manager", None))
        except wm.BuildError as exc:
            raise HTTPException(404, str(exc))

    @router.delete("/builds-sent/{sent_id}")
    def build_sent_remove(sent_id: str, request: Request):
        """Take one off the list: an admin dismissing it, or its sender
        withdrawing it."""
        from src import workstation_mcp as wm
        from src.auth_helpers import require_user
        user = require_user(request)
        _a_person_only(request, ONLY_A_PERSON_REVIEWS)
        try:
            require_admin(request)
            is_admin = True
        except HTTPException:
            is_admin = False
        try:
            return wm.sent_remove(sent_id, by=user, is_admin=is_admin)
        except wm.BuildError as exc:
            raise HTTPException(404, str(exc))
        except PermissionError as exc:
            raise HTTPException(403, str(exc))

    @router.put("/servers/{server_id}")
    async def update_server(
        server_id: str,
        request: Request,
        name: str = Form(None),
        transport: str = Form(None),
        command: str = Form(None),
        args: str = Form(None),
        env: str = Form(None),
        url: str = Form(None),
        oauth_config: str = Form(None),
    ):
        """Edit an existing MCP server in place, **keeping its id**.

        `P8-35`. Before this the only mutation on a configured server was the
        enable/disable toggle (`PATCH`, four lines up), so changing a command,
        an argument or a token meant `DELETE` + `POST`. That is not the same
        act:

        * `POST /servers` mints a fresh `uuid4()[:8]` (`add_server`, above), so
          every stored `mcp__<old id>__<tool>` stops resolving. `call_tool`
          splits the qualified name and looks the server id up in
          `self._sessions` (`src/mcp_manager.py`), so a scheduled task whose
          `output_target` is `mcp__<old id>__<tool>` — the scheduler dispatches
          on exactly that prefix, `TaskScheduler._deliver_task_result` — silently
          stops delivering.
        * `disabled_tools` is a column on the row. Deleting the row deletes the
          list, so every tool the operator had hidden from the agent comes back
          **enabled** on the replacement. That is the worst of the two: it is a
          privilege change disguised as an edit, and nothing reports it.

        **The decision this route writes down: the id is an identity, not a
        version.** An edit keeps it, so every stored reference keeps resolving,
        and `disabled_tools` is carried across unchanged — a tool the operator
        switched off stays off even if the command line under it changed
        completely (fail closed; an edit must not re-enable anything).
        `P8-48`'s `tool_overrides` joins it under the same rule for the same
        reason: a tool the operator marked as writing must not quietly revert
        to the server's word, or to a guess at its name, because somebody fixed
        a path in the command line.

        The one thing an edit *can* invalidate is a tool NAME: point the
        command at a different package and the names it offers change. Those
        entries are kept — re-pointing back must not have lost them — and
        returned as `stale_disabled_tools` — and the override entries the same
        way as `stale_tool_overrides` — so the operator can see what no longer
        matches instead of discovering it later.

        Fields left out are left alone. A field sent empty is set to empty —
        that is how `args`, `env`, `url` and `oauth_config` get cleared.
        Admin-only for the same reason `add_server` is: the command is executed
        on this host.
        """
        require_admin(request)

        def _write():
            db = SessionLocal()
            try:
                srv = db.query(McpServer).filter(McpServer.id == server_id).first()
                if not srv:
                    raise HTTPException(404, "Server not found")

                new_transport = srv.transport if transport is None else (transport or "").strip()
                new_command = srv.command if command is None else (command or "").strip() or None
                new_url = srv.url if url is None else (url or "").strip() or None
                new_name = srv.name if name is None else (name or "").strip()

                if not new_name:
                    raise HTTPException(400, "name cannot be empty")
                if new_transport not in ("stdio", "sse", "http"):
                    raise HTTPException(400, "transport must be one of: stdio, sse, http")
                # Validated against the MERGED row, not against what was sent.
                # Switching transport without resending the field it needs is the
                # edit that would otherwise save a row that cannot start.
                if new_transport == "stdio" and not new_command:
                    raise HTTPException(400, "command is required for stdio transport")
                if new_transport in ("sse", "http") and not new_url:
                    raise HTTPException(400, f"url is required for {new_transport.upper()} transport")

                parsed_args = (
                    json.loads(srv.args) if args is None and srv.args
                    else [] if args is None
                    else _parsed_json_field(args, "args", list, '["-y", "pkg"]')
                )
                parsed_env = (
                    json.loads(srv.env) if env is None and srv.env
                    else {} if env is None
                    else _parsed_json_field(env, "env", dict, '{"API_KEY": "..."}')
                )

                if oauth_config is None:
                    parsed_oauth_config = json.loads(srv.oauth_config) if srv.oauth_config else None
                elif not oauth_config.strip():
                    parsed_oauth_config = None
                else:
                    try:
                        parsed_oauth_config = _sanitize_mcp_oauth_config(json.loads(oauth_config))
                    except json.JSONDecodeError:
                        raise HTTPException(400, "oauth_config must be valid JSON")
                _apply_mcp_oauth_env(parsed_env, parsed_oauth_config)

                disabled_before = json.loads(srv.disabled_tools) if srv.disabled_tools else []
                # `P8-48`, under `P8-35`'s ruling and for the same reason: an id is
                # an identity, not a version. A tool the operator marked read-only
                # (or marked as writing, against a server that claimed otherwise)
                # keeps that mark when the command line under it changes, because
                # the mark is about the tool and the edit is about how it is
                # started. Kept rather than dropped for names the new command no
                # longer offers — re-pointing back must not have lost the answer —
                # and reported as `stale_tool_overrides`.
                overrides_before = normalize_tool_overrides(srv.tool_overrides)

                srv.name = new_name
                srv.transport = new_transport
                srv.command = new_command
                srv.args = json.dumps(parsed_args)
                srv.env = json.dumps(parsed_env)
                srv.url = new_url
                srv.oauth_config = json.dumps(parsed_oauth_config) if parsed_oauth_config else None
                # srv.id, srv.disabled_tools and srv.tool_overrides are
                # deliberately NOT touched.
                db.commit()
                was_enabled = bool(srv.is_enabled)
            finally:
                db.close()
            return (disabled_before, new_command, new_name, new_transport, new_url, overrides_before,
                    parsed_args, parsed_env, was_enabled)
        # `B1223`: the server's row is checked and written off the event loop; reconnecting it is the loop's.
        (disabled_before, new_command, new_name, new_transport, new_url, overrides_before,
         parsed_args, parsed_env, was_enabled) = await asyncio.to_thread(_write)

        # Re-launch so the operator sees the result of the edit now, not on the
        # next restart. A disabled server stays disabled and stays down: the
        # edit is a config change, not an enable.
        connected = False
        if was_enabled:
            await mcp_manager.disconnect_server(server_id)
            connected = await mcp_manager.connect_server(
                server_id=server_id,
                name=new_name,
                transport=new_transport,
                command=new_command,
                args=parsed_args,
                env=parsed_env,
                url=new_url,
            )

        offered = {
            t["name"] for t in mcp_manager.get_all_tools()
            if t["server_id"] == server_id
        }
        stale = sorted(n for n in disabled_before if n not in offered) if connected else []
        stale_overrides = (
            sorted(n for n in overrides_before if n not in offered) if connected else []
        )

        status = mcp_manager.get_server_status(server_id)
        return {
            "id": server_id,
            "name": new_name,
            "transport": new_transport,
            "is_enabled": was_enabled,
            "connected": connected,
            "status": status.get("status", "disconnected"),
            "tool_count": status.get("tool_count", 0),
            "error": status.get("error"),
            "auth_url": status.get("auth_url"),
            "needs_auth": status.get("status") == "needs_auth",
            # The id-stability contract, restated in the response so a client
            # never has to guess whether it is looking at a new server.
            "id_changed": False,
            "disabled_tools_kept": len(disabled_before),
            "stale_disabled_tools": stale,
            "tool_overrides_kept": len(overrides_before),
            "stale_tool_overrides": stale_overrides,
        }

    @router.post("/servers/{server_id}/reconnect")
    async def reconnect_server(server_id: str, request: Request):
        """Reconnect to an MCP server."""
        require_admin(request)
        # `B1223`: the row is read off the event loop; the connection is the loop's.
        srv = await asyncio.to_thread(_server_row, server_id)

        await mcp_manager.disconnect_server(server_id)

        args = json.loads(srv["args"]) if srv["args"] else []
        env = json.loads(srv["env"]) if srv["env"] else {}
        connected = await mcp_manager.connect_server(
            server_id=server_id,
            name=srv["name"],
            transport=srv["transport"],
            command=srv["command"],
            args=args,
            env=env,
            url=srv["url"],
        )

        status = mcp_manager.get_server_status(server_id)
        return {
            "connected": connected,
            "status": status.get("status", "disconnected"),
            "tool_count": status.get("tool_count", 0),
            "error": status.get("error"),
            "auth_url": status.get("auth_url"),
            "needs_auth": status.get("status") == "needs_auth",
        }

    @router.patch("/servers/{server_id}")
    async def toggle_server(server_id: str, request: Request, is_enabled: str = Form(...)):
        """Enable or disable an MCP server."""
        require_admin(request)
        enabled = request_flag(is_enabled)  # `B97`

        def _write():
            db = SessionLocal()
            try:
                row = db.query(McpServer).filter(McpServer.id == server_id).first()
                if not row:
                    raise HTTPException(404, "Server not found")
                row.is_enabled = enabled
                db.commit()
                return _server_fields(row)
            finally:
                db.close()
        # `B1223`: the switch is written off the event loop; the connection is the loop's.
        srv = await asyncio.to_thread(_write)

        if enabled:
            args = json.loads(srv["args"]) if srv["args"] else []
            env = json.loads(srv["env"]) if srv["env"] else {}
            await mcp_manager.connect_server(
                server_id=server_id,
                name=srv["name"],
                transport=srv["transport"],
                command=srv["command"],
                args=args,
                env=env,
                url=srv["url"],
            )
        else:
            await mcp_manager.disconnect_server(server_id)

        return {"id": server_id, "is_enabled": enabled}

    @router.delete("/servers/{server_id}")
    async def delete_server(server_id: str, request: Request):
        """Remove an MCP server.

        `B864`. The row carries the operator's `disabled_tools`, so deleting it
        deletes those choices, and a server added again starts with every tool
        on. The delete is not refused — removing a server is the operator's
        call — but it hands the list back as `dropped_disabled_tools`, which
        whatever re-adds the server can send to
        `PATCH /api/mcp/servers/{new_id}/tools` as `{"disabled": [...]}`, and
        says so in `message` for a person.

        `B1527`. The row carries `tool_overrides` too (`P8-48`): the
        operator's read-only answers and the descriptions the model is shown.
        Handed back the same way, as `dropped_tool_overrides` — the map that
        `PATCH` takes as `{"overrides": {...}}` — and said in `message`.
        """
        require_admin(request)
        # `B1223`: the row is read, and deleted, off the event loop; the
        # disconnect between them is the loop's.
        srv = await asyncio.to_thread(_server_row, server_id)
        name = srv["name"]
        dropped = dropped_disabled_tools(srv["disabled_tools"])
        overrides = dropped_tool_overrides(srv["tool_overrides"])

        await mcp_manager.disconnect_server(server_id)

        def _delete():
            db = SessionLocal()
            try:
                db.query(McpServer).filter(McpServer.id == server_id).delete()
                db.commit()
            finally:
                db.close()
        await asyncio.to_thread(_delete)
        said = dropped_tool_choices_sentence(name, dropped, overrides)
        return {
            "status": "deleted",
            "dropped_disabled_tools": dropped,
            "dropped_tool_overrides": overrides,
            "message": f"Removed '{name}'." + (f" {said}" if said else ""),
        }

    @router.get("/tools")
    def list_tools(request: Request):
        """List all discovered MCP tools across all connected servers."""
        require_admin(request)
        # `B1098` / `B889`. The one reader of "which tools has an operator
        # switched off" — the same function the agent loop and a workflow's
        # MCP step ask — so the tools this panel shows as hidden and the tools
        # the agent is denied cannot become two sets. This route had its own
        # copy of the query until then.
        disabled_map = load_disabled_map()
        return mcp_manager.get_all_tools(disabled_map)

    @router.get("/servers/{server_id}/tools")
    def list_server_tools(server_id: str, request: Request):
        """List all tools for a specific MCP server with enabled/disabled state."""
        require_admin(request)
        db = SessionLocal()
        try:
            srv = db.query(McpServer).filter(McpServer.id == server_id).first()
            if not srv:
                raise HTTPException(404, "Server not found")
            disabled_list = json.loads(srv.disabled_tools) if srv.disabled_tools else []
            disabled_set = set(disabled_list)
        finally:
            db.close()

        all_tools = mcp_manager.get_all_tools()
        server_tools = [t for t in all_tools if t["server_id"] == server_id]
        for t in server_tools:
            t["is_disabled"] = t["name"] in disabled_set
        return server_tools

    # An interactive default. A person is waiting on this one, so it is much
    # shorter than the agent-turn default in `src/mcp_manager.py`; the ceiling
    # and the "you cannot switch it off" rule live there, in one place, and
    # this only chooses a starting point (`Law 13`).
    _TEST_CALL_DEFAULT_TIMEOUT = 30.0

    @router.post("/servers/{server_id}/call")
    async def call_server_tool(server_id: str, request: Request):
        """Call one tool on one server and hand back exactly what it said.

        `P8-36`. Nothing in the app invoked an MCP tool from a route: the only
        way to find out whether a server you had just registered actually
        worked was to open a chat and hope the model chose the tool. This is
        the same call the agent makes — `McpManager.call_tool`, the public
        method with the normalised `{stdout, stderr, exit_code}` envelope — so
        there is one call path, not a test path and a real path (`Law 14`).

        Body: `{"tool": "<name>", "arguments": {...}, "timeout": <seconds>}`.
        Admin-only via `require_admin`, which is the gate `FORBIDDEN.md` Part 2
        pins; this route adds no second one.
        """
        require_admin(request)

        try:
            body = await request.json()
        except Exception:
            raise HTTPException(
                400,
                'body must be JSON, e.g. {"tool": "list_directory", "arguments": {"path": "/tmp"}}',
            )
        if not isinstance(body, dict):
            raise HTTPException(
                400,
                'body must be a JSON object, e.g. {"tool": "list_directory", "arguments": {}}',
            )

        tool_name = body.get("tool")
        if not isinstance(tool_name, str) or not tool_name.strip():
            raise HTTPException(400, "tool is required and must be a tool name")
        tool_name = tool_name.strip()

        arguments = body.get("arguments", {})
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise HTTPException(400, 'arguments must be a JSON object, e.g. {"path": "/tmp"}')

        # `resolve_mcp_call_timeout` clamps: absent / unusable → this default,
        # anything above `MCP_CALL_TIMEOUT_MAX_SECONDS` → the ceiling. A caller
        # cannot ask for no deadline, which is the state `P8-37` removed.
        requested = body.get("timeout", _TEST_CALL_DEFAULT_TIMEOUT)
        deadline = resolve_mcp_call_timeout(
            requested if requested is not None else _TEST_CALL_DEFAULT_TIMEOUT
        )

        def _read():
            db = SessionLocal()
            try:
                srv = db.query(McpServer).filter(McpServer.id == server_id).first()
                if not srv:
                    raise HTTPException(404, "Server not found")
                server_name = srv.name
                disabled = set(json.loads(srv.disabled_tools) if srv.disabled_tools else [])
            finally:
                db.close()
            return disabled, server_name
        # `B1223`: the server's row is read off the event loop.
        disabled, server_name = await asyncio.to_thread(_read)

        # Say which of the three things is wrong, rather than returning a tool
        # error for a server that was never up (`Law 15`).
        status = mcp_manager.get_server_status(server_id)
        state = status.get("status", "disconnected")
        if state != "connected":
            detail = f"'{server_name}' is {state}, so it has no tools to call"
            if status.get("error"):
                detail += f" — {status['error']}"
            raise HTTPException(409, detail)

        offered = sorted(
            t["name"] for t in mcp_manager.get_all_tools()
            if t["server_id"] == server_id
        )
        if tool_name not in offered:
            shown = ", ".join(_safe_token(n) for n in offered[:20]) or "(none)"
            more = f" …and {len(offered) - 20} more" if len(offered) > 20 else ""
            raise HTTPException(
                404,
                f"'{server_name}' offers no tool called '{_safe_token(tool_name)}'. "
                f"It offers: {shown}{more}",
            )

        started = time.monotonic()
        result = await mcp_manager.call_tool(
            f"mcp__{server_id}__{tool_name}", arguments, timeout=deadline
        )
        duration_ms = round((time.monotonic() - started) * 1000)

        return {
            "server_id": server_id,
            "server_name": server_name,
            "tool": tool_name,
            "timeout": deadline,
            "timeout_max": MCP_CALL_TIMEOUT_MAX_SECONDS,
            "duration_ms": duration_ms,
            "exit_code": result.get("exit_code", 0),
            "ok": result.get("exit_code", 0) == 0,
            "timed_out": bool(result.get("timed_out")),
            "stdout": result.get("stdout", ""),
            "stderr": result.get("stderr", ""),
            "error": result.get("error"),
            "image_count": len(result.get("images") or []),
            # A tool hidden from the agent is still callable here — this route
            # is the operator testing their own server, not the model reaching
            # past a switch they set. Reported so a working test on a tool the
            # agent never uses is not a mystery.
            "tool_is_disabled": tool_name in disabled,
        }

    @router.patch("/servers/{server_id}/tools")
    async def update_disabled_tools(server_id: str, request: Request):
        """What the operator says about this server's tools.

        Two keys, both optional, and a key that is absent is **left alone** —
        so the existing caller that sends only `{"disabled": [...]}` keeps its
        exact old behaviour and cannot wipe an override by not mentioning it
        (`Law 1`).

        * `{"disabled": ["name", ...]}` — hide these from the model. Unchanged.
        * `{"overrides": {"name": {"read_only": true}}}` — `P8-48`. The
          operator's own answer to *is this tool safe in plan mode*, for the
          large majority of tools where the server ships no `readOnlyHint` and
          the verdict is otherwise a guess at the leading verb of the name.
          `{"name": null}` or `{"name": {}}` removes an entry, which is how an
          operator takes a correction back and returns the tool to whatever the
          server and the heuristic say.
        * `{"overrides": {"name": {"description": "..."}}}` — `P8-48`, re-cut
          (`D-2026-09-27-02`). What the model is told the tool does, in place
          of the server's own description, in every channel the model reads
          (`description_verdict`). Plain text, at most
          `MCP_TOOL_DESCRIPTION_MAX` characters — refused past that, never
          cut. The two keys merge independently, and `null` for one of them
          takes back that one and leaves the other.

        **Both keys on one route rather than a second route, because they are
        one act**: they are the two things a person can say about one tool from
        one panel, they are stored on one row, and `PUT /servers/{id}` has to
        carry both across an edit. A second endpoint would be the `Law 13`
        shape — and this one already had `require_admin`, which is the control
        `FORBIDDEN.md` Part 2 pins and which the new key inherits rather than
        re-spelling.

        **The override can widen what plan mode runs, and that is deliberate
        and reported.** Marking a tool read-only lets plan mode call it. The
        person doing it is an admin who registered the server, the response
        names every tool the connected server does not offer
        (`unknown_tools`), and the browser states the consequence in words
        beside the control. What it cannot do is re-enable a tool: `disabled`
        and `overrides` are separate keys on separate columns, and an override
        on a disabled tool leaves it disabled.
        """
        require_admin(request)
        # `B1223`: whether the server is there is read off the event loop (a
        # missing one is a 404 before the body is read, as it was), then the
        # change is written off it too.
        await asyncio.to_thread(_server_row, server_id)
        body = await request.json()

        def _db_work():
            db = SessionLocal()
            try:
                srv = db.query(McpServer).filter(McpServer.id == server_id).first()
                if not srv:
                    raise HTTPException(404, "Server not found")
                if not isinstance(body, dict):
                    raise HTTPException(
                        400, 'body must be a JSON object, e.g. {"disabled": ["write_file"]}'
                    )

                if "disabled" in body:
                    disabled = body.get("disabled", [])
                    if not isinstance(disabled, list):
                        raise HTTPException(400, "disabled must be a list of tool names")
                    srv.disabled_tools = json.dumps(disabled) if disabled else None
                else:
                    disabled = json.loads(srv.disabled_tools) if srv.disabled_tools else []

                descriptions_before = {
                    n: e.get("description")
                    for n, e in normalize_tool_overrides(srv.tool_overrides).items()
                }
                if "overrides" in body:
                    sent = body.get("overrides")
                    if sent is None:
                        sent = {}
                    if not isinstance(sent, dict):
                        raise HTTPException(
                            400,
                            'overrides must be an object keyed by tool name, '
                            'e.g. {"query_rows": {"read_only": true}}',
                        )
                    # Merge rather than replace: a panel sends the one tool the
                    # person just answered, not the whole server. `null` / `{}`
                    # against a name is the erase, and `normalize_tool_overrides`
                    # drops empty entries so "no opinion" has one spelling.
                    #
                    # `P8-48` (re-cut): an entry now holds two answers, so the
                    # merge goes one level down — `{"read_only": true}` must not
                    # take the operator's wording with it, and `Server's answer`
                    # on the read-only buttons sends `{"read_only": null}`, which
                    # takes back that one key and nothing else. `null` or `{}` for
                    # the whole entry still takes back both, as it always did.
                    merged = normalize_tool_overrides(srv.tool_overrides)
                    for name, value in sent.items():
                        if not isinstance(name, str) or not name.strip():
                            raise HTTPException(400, "override keys must be tool names")
                        if tool_override_name(name) is None:
                            # Stored under any other key it would never match
                            # the tool — the defect this replaced truncated long
                            # names and then ignored the answer.
                            raise HTTPException(
                                400,
                                f"'{_safe_token(name)}' cannot be stored as a tool name: "
                                f"a name is at most {MCP_TOOL_OVERRIDE_NAME_MAX} characters, "
                                "with no spaces at either end and no control characters.",
                            )
                        if value is None or value == {}:
                            merged.pop(name, None)
                            continue
                        if not isinstance(value, dict):
                            raise HTTPException(
                                400,
                                f"override for '{_safe_token(name)}' must be an object, "
                                'e.g. {"read_only": true}',
                            )
                        unknown = [k for k in value if k not in ("read_only", "description")]
                        if unknown:
                            raise HTTPException(
                                400,
                                f"override for '{_safe_token(name)}' has no key "
                                f"'{_safe_token(unknown[0])}'. The keys are read_only "
                                "(true or false) and description (text), and null for "
                                "either takes that answer back.",
                            )
                        entry = dict(merged.get(name, {}))
                        if "read_only" in value:
                            read_only = value["read_only"]
                            if read_only is None:
                                entry.pop("read_only", None)
                            elif isinstance(read_only, bool):
                                entry["read_only"] = read_only
                            else:
                                raise HTTPException(
                                    400,
                                    f"read_only for '{_safe_token(name)}' must be true or false",
                                )
                        if "description" in value:
                            sent_text = value["description"]
                            if sent_text is None:
                                entry.pop("description", None)
                            elif not isinstance(sent_text, str):
                                raise HTTPException(
                                    400,
                                    f"description for '{_safe_token(name)}' must be text, "
                                    "or null to go back to the server's own.",
                                )
                            else:
                                text = clean_tool_description(sent_text)
                                if text is None:
                                    raise HTTPException(
                                        400,
                                        f"description for '{_safe_token(name)}' is empty. "
                                        "To go back to the server's own description, send null.",
                                    )
                                # Refused, not cut: storing less than was typed,
                                # with a 200, is the silent kind of wrong.
                                if len(text) > MCP_TOOL_DESCRIPTION_MAX:
                                    raise HTTPException(
                                        400,
                                        f"description for '{_safe_token(name)}' is "
                                        f"{len(text)} characters; the limit is "
                                        f"{MCP_TOOL_DESCRIPTION_MAX}.",
                                    )
                                entry["description"] = text
                        if entry:
                            merged[name] = entry
                        else:
                            merged.pop(name, None)
                    overrides = normalize_tool_overrides(merged)
                    srv.tool_overrides = json.dumps(overrides) if overrides else None
                else:
                    overrides = normalize_tool_overrides(srv.tool_overrides)

                db.commit()

                # `P8-48` (re-cut). A description is text the model reads, and the
                # prompt block and the tool index both cache on the manager's
                # generation. Moved only when a description actually changed: a
                # read-only answer alters nothing the model reads.
                descriptions_after = {n: e.get("description") for n, e in overrides.items()}
                if {n: d for n, d in descriptions_before.items() if d} != \
                        {n: d for n, d in descriptions_after.items() if d}:
                    mcp_manager.tool_descriptions_changed()

                # Same honesty as `PUT`'s `stale_disabled_tools`: a name that no
                # longer matches anything the server offers is kept (a typo today
                # may be a tool tomorrow, and re-pointing the command back must not
                # have lost the answer) and reported now rather than discovered
                # later.
                offered = {
                    t["name"] for t in mcp_manager.get_all_tools()
                    if t["server_id"] == server_id
                }
                unknown_tools = sorted(n for n in overrides if n not in offered) if offered else []

                return {
                    "id": server_id,
                    "disabled_count": len(disabled),
                    "override_count": len(overrides),
                    "overrides": overrides,
                    "unknown_tools": unknown_tools,
                }
            finally:
                db.close()
        return await asyncio.to_thread(_db_work)

    # ── OAuth flow for Google MCP servers ──────────────────────────

    @router.get("/oauth/authorize/{server_id}")
    def oauth_authorize(server_id: str, request: Request):
        """Show OAuth authorization page with Google sign-in link."""
        require_admin(request)
        db = SessionLocal()
        try:
            srv = db.query(McpServer).filter(McpServer.id == server_id).first()
            if not srv:
                raise HTTPException(404, "Server not found")
            if not srv.oauth_config:
                raise HTTPException(400, "Server has no OAuth config")

            oauth_cfg = _sanitize_mcp_oauth_config(json.loads(srv.oauth_config))
            keys_file = oauth_cfg.get("keys_file", "")
            if not keys_file or not os.path.exists(keys_file):
                raise HTTPException(400, "OAuth keys file not found")

            with open(keys_file, encoding="utf-8") as f:
                keys_data = json.load(f)
            keys = keys_data.get("installed") or keys_data.get("web")
            if not keys:
                raise HTTPException(400, "Invalid OAuth keys file format")

            client_id = keys["client_id"]
            scopes = oauth_cfg.get("scopes", [])

            # For Desktop App creds, default to localhost — the user will
            # paste the resulting URL back if they're on a different device.
            redirect_uri = _mcp_oauth_redirect_uri()

            # `B1956`. The state was the server id itself, so the callback took
            # back any code for that id. It is signed now, with who pressed
            # Reconnect, by the helper mail sign-in uses; `mcp:` keeps a mail
            # sign-in's state from passing for this one.
            from routes.email_helpers import make_oauth_state
            state = make_oauth_state("mcp:" + server_id,
                                     getattr(request.state, "current_user", None) or "")
            params = {
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": " ".join(scopes),
                "access_type": "offline",
                "prompt": "consent",
                "state": state,
            }
            auth_url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(params)

            # Determine if user is accessing from the same machine
            host = request.headers.get("host", "")
            is_local = host.startswith("localhost") or host.startswith("127.0.0.1")

            if is_local:
                # Same machine — just redirect, callback will work directly
                return RedirectResponse(auth_url)
            else:
                # Remote device — show paste-back page
                return HTMLResponse(_oauth_authorize_page(auth_url, server_id, redirect_uri))
        finally:
            db.close()

    @router.get("/oauth/callback")
    async def oauth_callback(request: Request, code: str = "", state: str = "",
                             iss: Optional[str] = None):
        """Handle OAuth callback. Generic MCP OAuth flows resolve via the
        pending-state registry; Google flows fall through to the legacy path.
        `B621`: `iss` (RFC 9207) is passed on — see `resolve_pending`.

        `B1829`. `code` and `state` were required, so a provider's redirect
        without a code (consent declined) answered FastAPI's 422 JSON; and any
        state the registry did not hold was taken for a Google server's id, so
        a generic sign-in that had outlived its wait was told "Server not
        found." Each now gets a page that says what happened. `require_admin`
        stays the first thing asked (`FORBIDDEN.md` Part 2): upstream's fix
        moved it below the registry, and that half is not taken."""
        require_admin(request)
        if not state:
            return HTMLResponse(_oauth_result_page("Error", _OAUTH_NO_STATE), status_code=400)
        if not code:
            return HTMLResponse(_oauth_result_page("Error", _OAUTH_NO_CODE), status_code=400)
        from src.mcp_oauth import resolve_pending
        if resolve_pending(state, code, iss):
            return HTMLResponse(_oauth_result_page(
                "Authorization Successful",
                "The MCP server is connecting. You can close this window and return to Pantheon.",
                success=True,
            ))
        # Legacy Google path. `B1956`: only a state signed at Reconnect, for
        # the person signed in now, names the server. A bare server id was a
        # link anyone could build, and a lax session cookie rides a top-level
        # GET, so one click by an admin swapped the server's Google account.
        # `B1829`: a state that signs nothing for an MCP server is a sign-in
        # Pantheon is no longer waiting for (a generic one that outlived its
        # wait or was cut off by a restart, or a link nobody here started),
        # and its page says so rather than "Server not found.".
        from routes.email_helpers import verify_oauth_state
        signed = verify_oauth_state(state) or {}
        account = str(signed.get("a") or "")
        person = getattr(request.state, "current_user", None) or ""
        if not account.startswith("mcp:"):
            return HTMLResponse(_oauth_result_page(*_OAUTH_EXPIRED), status_code=400)
        if (signed.get("o") or "") != person:
            return HTMLResponse(_oauth_result_page(
                "Authorization expired",
                "This sign-in was not started from your Pantheon session. "
                "Press Reconnect in Settings and sign in again.",
            ), status_code=400)
        return await _exchange_and_connect(account[len("mcp:"):], code, request)

    @router.post("/oauth/exchange/{server_id}")
    async def oauth_exchange(server_id: str, request: Request, callback_url: str = Form(...)):
        """Manual code exchange — user pastes the callback URL from their browser."""
        require_admin(request)
        try:
            parsed = urllib.parse.urlparse(callback_url)
            params = urllib.parse.parse_qs(parsed.query)
            code = params.get("code", [None])[0]
            if not code:
                return HTMLResponse(_oauth_result_page("Error", "No authorization code found in the URL. Make sure you copied the full URL from your browser."), status_code=400)
        except Exception:
            return HTMLResponse(_oauth_result_page("Error", "Invalid URL format."), status_code=400)

        # Generic MCP OAuth: if the pasted URL carries a state we are waiting on,
        # resolve it directly (the background connect finishes the handshake).
        state = params.get("state", [None])[0]
        from src.mcp_oauth import resolve_pending
        if state and resolve_pending(state, code, params.get("iss", [None])[0]):
            return HTMLResponse(_oauth_result_page(
                "Authorization Successful",
                "The MCP server is connecting. You can close this window and return to Pantheon.",
                success=True,
            ))

        # `B1829`. A Google server's paste-back goes to Google as it always
        # did, a state in the URL or not. Anything else is a generic sign-in
        # the registry no longer holds, which was told "No OAuth config." (the
        # server has none: it signs in another way).
        if await asyncio.to_thread(_is_legacy_google_flow, server_id):
            return await _exchange_and_connect(server_id, code, request)
        if not state:
            return HTMLResponse(_oauth_result_page("Error", _OAUTH_NO_STATE), status_code=400)
        return HTMLResponse(_oauth_result_page(*_OAUTH_EXPIRED), status_code=400)

    async def _exchange_and_connect(server_id: str, code: str, request: Request):
        """Exchange auth code for tokens and connect the MCP server."""
        db = SessionLocal()
        try:
            srv = db.query(McpServer).filter(McpServer.id == server_id).first()
            if not srv:
                return HTMLResponse(_oauth_result_page("Error", "Server not found."), status_code=404)
            if not srv.oauth_config:
                return HTMLResponse(_oauth_result_page("Error", "No OAuth config."), status_code=400)

            oauth_cfg = _sanitize_mcp_oauth_config(json.loads(srv.oauth_config))
            keys_file = oauth_cfg.get("keys_file", "")
            token_file = oauth_cfg.get("token_file", "")
            if not keys_file or not token_file:
                raise HTTPException(400, "OAuth keys/token file not configured")

            with open(keys_file, encoding="utf-8") as f:
                keys_data = json.load(f)
            keys = keys_data.get("installed") or keys_data.get("web")
            client_id = keys["client_id"]
            client_secret = keys["client_secret"]

            redirect_uri = _mcp_oauth_redirect_uri()

            # `B1014`: Google's token endpoint — paced, and routed.
            token_url = "https://oauth2.googleapis.com/token"
            async with httpx.AsyncClient(mounts=paced_http.direct_mounts(token_url)) as client:
                resp = await paced_http.request(
                    "POST", token_url, client=client, authenticated=True,
                    data={
                        "code": code,
                        "client_id": client_id,
                        "client_secret": client_secret,
                        "redirect_uri": redirect_uri,
                        "grant_type": "authorization_code",
                    },
                )

            if resp.status_code != 200:
                err = resp.text
                logger.error(f"OAuth token exchange failed: {err}")
                return HTMLResponse(_oauth_result_page("Authorization Failed", f"Google returned an error: {err}"), status_code=400)

            tokens = resp.json()
            logger.info(f"OAuth tokens received for server {server_id}")

            # Save tokens to the file the MCP package expects
            os.makedirs(os.path.dirname(token_file), exist_ok=True)
            with open(token_file, "w", encoding="utf-8") as f:
                json.dump(tokens, f, indent=2)
            logger.info(f"Saved OAuth tokens to {token_file}")

            # Attempt to connect the MCP server now
            args = json.loads(srv.args) if srv.args else []
            env = json.loads(srv.env) if srv.env else {}
            connected = await mcp_manager.connect_server(
                server_id=server_id,
                name=srv.name,
                transport=srv.transport,
                command=srv.command,
                args=args,
                env=env,
                url=srv.url,
            )

            if connected:
                status = mcp_manager.get_server_status(server_id)
                tool_count = status.get("tool_count", 0)
                return HTMLResponse(_oauth_result_page(
                    "Authorization Successful",
                    f"{srv.name} connected with {tool_count} tools. You can close this window.",
                    success=True,
                ))
            else:
                status = mcp_manager.get_server_status(server_id)
                return HTMLResponse(_oauth_result_page(
                    "Authorized but Connection Failed",
                    f"Tokens saved, but the server failed to connect: {status.get('error', 'unknown error')}. Try reconnecting from Settings.",
                ))
        except HTTPException as e:
            logger.warning(f"OAuth callback rejected: {e.detail}")
            return HTMLResponse(_oauth_result_page("Error", str(e.detail)), status_code=e.status_code)
        except Exception as e:
            logger.exception(f"OAuth callback error: {e}")
            return HTMLResponse(_oauth_result_page("Error", str(e)), status_code=500)
        finally:
            db.close()

    return router


def _oauth_authorize_page(
    auth_url: str,
    server_id: str,
    redirect_uri: str,
) -> str:
    """Page with Google sign-in link and URL paste-back form for remote access."""
    # Escape values interpolated into the page: `server_id` comes from the OAuth
    # state and is not trusted.
    auth_url = html.escape(auth_url, quote=True)
    server_id = html.escape(server_id, quote=True)
    redirect_uri = html.escape(redirect_uri, quote=True)
    return f"""<!DOCTYPE html>
<html><head>
<meta charset="UTF-8"><title>Authorize — Pantheon</title>
<style>
  body {{ font-family: 'Fira Code', monospace; background: #0f0f0f; color: #e0e0e0;
    display: flex; justify-content: center; align-items: center; min-height: 100vh; }}
  .card {{ background: #1a1a1a; border: 1px solid #333; border-radius: 12px;
    padding: 2rem; max-width: 480px; text-align: center; }}
  h2 {{ color: #e06c75; margin-bottom: 0.5rem; font-size: 1.1rem; }}
  p {{ color: #aaa; font-size: 0.82rem; line-height: 1.6; margin: 0.8rem 0; }}
  .step {{ text-align: left; color: #ccc; font-size: 0.82rem; line-height: 1.7; margin: 1rem 0; }}
  .step b {{ color: #e06c75; }}
  a.auth-link {{
    display: inline-block; margin: 1rem 0; padding: 0.6rem 1.5rem;
    background: #e06c75; color: #fff; text-decoration: none; border-radius: 6px;
    font-weight: 600; font-size: 0.9rem;
  }}
  a.auth-link:hover {{ background: #c55; }}
  input[type=text] {{
    width: 100%; padding: 0.5rem; margin: 0.5rem 0;
    background: #0f0f0f; border: 1px solid #333; border-radius: 6px;
    color: #e0e0e0; font-family: 'Fira Code', monospace; font-size: 0.8rem;
  }}
  input:focus {{ outline: none; border-color: #e06c75; }}
  button {{
    padding: 0.5rem 1.5rem; border: none; border-radius: 6px;
    background: #e06c75; color: #fff; font-weight: 600; cursor: pointer;
    font-family: 'Fira Code', monospace; font-size: 0.85rem; margin-top: 0.3rem;
  }}
  button:hover {{ background: #c55; }}
  .divider {{ border-top: 1px solid #333; margin: 1.2rem 0; }}
</style></head>
<body><div class="card">
  <h2>Authorize Google Account</h2>
  <div class="step">
    <b>1.</b> Click the button below to sign in with Google<br>
    <b>2.</b> After approving, your browser will show an error page — that's normal<br>
    <b>3.</b> Copy the full URL from your browser's address bar<br>
    <b>4.</b> Paste it below and click Connect
  </div>
  <a class="auth-link" href="{auth_url}" target="_blank" rel="noopener">Sign in with Google</a>
  <div class="divider"></div>
  <!-- Relative action: the browser resolves it against the origin this page was
       served from, so the form follows the user through any proxy without the
       app having to know the scheme or the host. An absolute http:// action is
       blocked as mixed content on exactly the HTTPS deployments that need
       paste-back, and request.url.scheme cannot be trusted to spot them —
       uvicorn only honours X-Forwarded-Proto from a peer in
       --forwarded-allow-ips, which defaults to 127.0.0.1 and excludes a proxy
       arriving over the Docker bridge. -->
  <form method="POST" action="/api/mcp/oauth/exchange/{server_id}">
    <p>Paste the URL from your browser after signing in:</p>
    <input type="text" name="callback_url" placeholder="{redirect_uri}?code=..." required>
    <br><button type="submit">Connect</button>
  </form>
</div></body></html>"""


def _oauth_result_page(title: str, message: str, success: bool = False) -> str:
    """Generate a simple HTML page for the OAuth result."""
    safe_title = html.escape(title)
    safe_message = html.escape(message)
    color = "#00661a" if success else "#e06c75"
    icon = "&#10003;" if success else "&#10007;"
    return f"""<!DOCTYPE html>
<html><head>
<meta charset="UTF-8"><title>{safe_title}</title>
<style>
  body {{ font-family: 'Fira Code', monospace; background: #0f0f0f; color: #e0e0e0;
    display: flex; justify-content: center; align-items: center; min-height: 100vh; }}
  .card {{ background: #1a1a1a; border: 1px solid #333; border-radius: 12px;
    padding: 2rem; max-width: 420px; text-align: center; }}
  .icon {{ font-size: 3rem; color: {color}; margin-bottom: 1rem; }}
  h2 {{ color: {color}; margin-bottom: 0.5rem; font-size: 1.1rem; }}
  p {{ color: #aaa; font-size: 0.85rem; line-height: 1.5; }}
</style></head>
<body><div class="card">
  <div class="icon">{icon}</div>
  <h2>{safe_title}</h2>
  <p>{safe_message}</p>
</div></body></html>"""
