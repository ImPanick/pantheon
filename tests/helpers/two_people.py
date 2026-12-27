# SPDX-License-Identifier: AGPL-3.0-or-later
"""Two people on the real app, and one of them asking every route for the
other's things.

Run as a program (`python -m tests.helpers.two_people`, with its own data
folder in PANTHEON_DATA_DIR) by `tests/test_everyone_reaches_only_their_own.py`.
It is general on purpose:

* **every table** with rows of a person's gets one row for each of the two,
  made from its columns, and what lives in files is made through the routes;
* **every route** the app serves is asked, its path, query and body filled from
  the names they use (`PATHS`, `FIELDS`). A path name neither knows is
  reported, so a new route says what it takes before it passes;
* **every tool** an agent has is called for the second with the first's ids,
  names and folders, past the list of tools a member's agent may not use, so
  that list isn't what stands between them;
* **both at once** ask for everything they have lists of, so what the process
  keeps for one is not answered to the other;
* **what is looked for** needs no knowledge of the route: any word or id of the
  first person's in the second's answers, any row or file of theirs that
  changed, and whatever the next account of their name can see.

A person's words all hold "zebra", the other's "yak"."""
from __future__ import annotations

import asyncio
import collections
import concurrent.futures
import datetime
import hashlib
import importlib
import inspect
import json
import os
import re
import sqlite3
import struct
import sys
import threading
import time
import uuid
import zlib
from pathlib import Path

DATA = Path(os.environ["PANTHEON_DATA_DIR"])
ADMIN, FIRST, OTHER = "ada", "amara", "bo"
WORD = {FIRST: "zebra", OTHER: "yak"}
PASSWORD = "correct-horse-9-battery"
NOWHERE = "http://127.0.0.1:9/v1"


# ── the app, served, with three accounts and a workstation ──────────────────

import httpx                                                          # noqa: E402
import uvicorn                                                        # noqa: E402
from pydantic import BaseModel                                        # noqa: E402
from sqlalchemy import insert, select                                 # noqa: E402

import core.database as database                                      # noqa: E402
from core.auth import DEFAULT_PRIVILEGES                              # noqa: E402
from routes.auth_routes import SESSION_COOKIE                         # noqa: E402

app_module = importlib.import_module("app")     # this is a program of its own: nothing is left behind in a test's process

AUTH = app_module.auth_manager
TABLES = {t.name: t for t in database.Base.metadata.sorted_tables}
BASE = ""


def serve() -> None:
    global BASE
    assert AUTH.setup(ADMIN, PASSWORD)
    for name in (FIRST, OTHER):
        account(name)
    server = uvicorn.Server(uvicorn.Config(app_module.app, host="127.0.0.1", port=0,
                                           log_level="error", access_log=False))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    BASE = "http://127.0.0.1:%d" % server.servers[0].sockets[0].getsockname()[1]


def account(name: str) -> None:
    assert AUTH.create_user(name, PASSWORD)
    AUTH.set_privileges(name, {k: True for k in DEFAULT_PRIVILEGES
                               if k.startswith("can_") and k != "can_run_instance"})


def client(name: str, timeout: float = 6) -> httpx.Client:
    c = httpx.Client(base_url=BASE, timeout=timeout, trust_env=False)
    c.cookies.set(SESSION_COOKIE, AUTH.create_session_trusted(name))
    return c


# ── one row of each person's in every table ─────────────────────────────────

#: Install-wide, keyed by a digest, or made through a route below.
NOT_SEEDED = set("""code_projects code_goal_bindings audit_destinations telemetry_sources telemetry_targets
label_compartments leader_leases sensitivity_labels mcp_servers webhooks host_jobs host_runner_links
managed_hosts host_autopilot_windows host_autopilot_actions groups group_members group_spend
group_library_items brand_kits events session_labels label_keys label_memories label_quarantine
chat_data_keys chat_participant_keys vault_keys vault_items grants template_counters design_shares
workstation_pairs workstation_watches auto_approve_acceptances""".split())
#: A column naming a row of another table, where the name alone doesn't say it.
POINTS_AT = {"session_id": "sessions", "subject_id": "sessions", "document_id": "documents",
             "task_id": "scheduled_tasks", "run_id": "task_runs", "hire_id": "agent_hires", "board_id": "boards",
             "card_id": "board_cards", "other_id": "board_cards", "column_id": "board_columns",
             "stage_id": "board_stages", "album_id": "gallery_albums", "cover_id": "gallery_images",
             "source_image_id": "gallery_images", "calendar_id": "calendars", "workflow_id": "workflows",
             "template_id": "document_templates", "space_id": "apollo_spaces", "reader_id": "apollo_spaces",
             "goal_id": "apollo_tasks", "grant_id": "apollo_grants", "note_id": "notes",
             "project_id": "code_projects", "entry_id": "infra_entries", "record_id": "task_run_nodes",
             "endpoint_id": "model_endpoints", "host_id": "managed_hosts", "window_id": "host_autopilot_windows"}
OF_APOLLO = {"code_child_sessions", "apollo_fleet_links", "apollo_progress", "apollo_messages", "apollo_notes",
             "apollo_agent_proposals"}
GRAPH = json.dumps({"v": 1, "nodes": [], "edges": []})
#: What a column holds when its type alone would make a row the app can't read.
VALUES = {"task_runs.status": "success", "apollo_tasks.state": "needs_you", "apollo_tasks.kind": "goal",
          "documents.language": "markdown", "document_templates.language": "markdown",
          "scheduled_tasks.status": "paused", "scheduled_tasks.schedule": "daily",
          "scheduled_tasks.scheduled_time": "09:00", "scheduled_tasks.task_type": "llm",
          "scheduled_tasks.tz_name": "UTC", "scheduled_tasks.trigger_type": "schedule", "workflows.graph": GRAPH,
          "workflow_versions.graph": GRAPH, "board_columns.kind": "todo", "board_stages.kind": "sprint",
          "infra_plans.plan": "{}", "infra_changes.state": "applied", "chat_messages.role": "user",
          "sessions.endpoint_url": NOWHERE, "sessions.mode": "chat", "email_accounts.imap_host": "127.0.0.1",
          "email_accounts.smtp_host": "127.0.0.1", "model_endpoints.base_url": NOWHERE,
          "model_endpoints.cached_models": '["{word}-model"]', "design_notes.kind": "design",
          "calendars.source": "local", "calendar_events.rrule": "", "agent_hires.status": "on",
          "crew_members.enabled_tools": "[]", "crew_members.is_default_assistant": True,
          "tool_allow_rules.match_kind": "tool", "tool_allow_rules.project": "", "apollo_grants.scope": "documents",
          "apollo_trust.state": "granted", "notifications.link": "/notes", "design_systems.scope": "person",
          "task_run_nodes.status": "success", "editor_drafts.payload": '{"{word}": 1}', "memories.category": "fact",
          "gallery_images.filename": "{word}pic.png",
          # Done with, so the app's own rounds leave them as they are: nobody else changed them.
          "notifications.delivered_at": datetime.datetime(2026, 12, 20, 9, 0), "host_long_jobs.state": "ended",
          "host_long_jobs.settled": True, "host_long_jobs.cleared": True}
#: Free text worth filling although the column may be empty or has a default.
TEXT = re.compile(r"^(title|name|summary|description|content|body|prompt|text|address|location|caption|imap_user|"
                  r"smtp_user|from_address|current_content|notes?|label|tags|answer|request|applies_when|"
                  r"(imap|smtp)_password)$")


def row_id(who: str, table: str) -> str:
    return str(uuid.uuid5(uuid.UUID(int=7), who + table))


def _cell(who: str, table: str, column) -> object:
    word, name, kind = WORD[who], column.name, type(column.type).__name__
    if f"{table}.{name}" in VALUES:
        given = VALUES[f"{table}.{name}"]
        return given.replace("{word}", word) if isinstance(given, str) else given
    if name in ("owner", "account", "username") and table not in ("ledger_entries", "git_credentials"):
        return who
    if name == "owner_key":
        return "u:" + who
    if name in ("owner_id", "account_id", "recipient_id", "requester_id", "taken_by_id", "subject_owner"):
        return AUTH.account_id(who)
    if name == "reviewer_id":
        return AUTH.account_id(ADMIN)
    if name in ("author", "created_by", "actor", "by"):
        return who
    if name in POINTS_AT:
        return row_id(who, "apollo_tasks" if name == "task_id" and table in OF_APOLLO else POINTS_AT[name])
    if column.primary_key:
        return row_id(who, table) if name in ("id", "uid") else f"{word}-{name}"
    if column.nullable and not (kind in ("String", "Text") and TEXT.match(name)):
        return None
    if kind in ("DateTime", "Date"):
        return datetime.datetime(2026, 12, 20, 9, 0)
    if kind == "Boolean":
        return False
    if kind in ("Integer", "Float", "BigInteger"):
        return 1
    if kind == "JSON":
        return None if column.nullable else {}
    return f"{word} {table} {name}"[:getattr(column.type, "length", None) or 200]


def seed(who: str) -> dict:
    """The rows, as `{table: its primary key}`."""
    made = {}
    for table in database.Base.metadata.sorted_tables:
        if table.name in NOT_SEEDED:
            continue
        cells = {}
        for c in table.columns:
            if c.primary_key and type(c.type).__name__ in ("Integer", "BigInteger"):
                continue
            plain = c.default is not None and not callable(getattr(c.default, "arg", None))
            if plain and f"{table.name}.{c.name}" not in VALUES and not TEXT.match(c.name):
                continue
            cells[c.name] = _cell(who, table.name, c)
        with database.engine.begin() as con:
            con.execute(insert(table).values(**cells))
        key = next(c.name for c in table.columns if c.primary_key)
        if cells.get(key):
            made[table.name] = cells[key]
    return made


# ── and what is made through the routes ─────────────────────────────────────

def _png(shade: int) -> bytes:
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    rows = b"".join(b"\0" + bytes((shade, 30, 30)) * 8 for _ in range(8))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 8, 8, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def _project(who: str, mount: Path) -> str:
    from src.workstation_access import workstation_for
    from workstation import protocol as P
    station, unix = workstation_for(who)

    async def make():
        await station.ensure(unix)
        root = f"{os.path.realpath(mount)}/{P.project_folder(who)}/shop"
        for name in ("app.py", WORD[who] + ".txt"):
            await station.write(unix, f"{root}/{name}", f"# {WORD[who]} code\n".encode(), make_dirs=True)
        return root
    return asyncio.run(make())


def make(who: str, mount: Path) -> dict:
    c, w, made = client(who, 20), WORD[who], {}

    def add(kind, path, pick, method="POST", **send):
        r = c.request(method, path, **send)
        assert r.status_code < 300, (kind, r.status_code, r.text[:300])
        made[kind] = pick(r.json())

    def named(key):
        return lambda j: (j.get(key) or j)["id"]
    add("chat", "/api/session", named("session"), data={"name": f"{w} chat", "endpoint_id": "shared", "model": "m",
        "endpoint_url": NOWHERE, "skip_validation": "true"})
    c.post(f"/api/session/{made['chat']}/message", json={"role": "user", "content": f"{w} said a thing"})
    add("snapshot", f"/api/session/{made['chat']}/snapshots", named("snapshot"), json={})
    c.post("/api/memory/add", json={"text": f"{w} remembers", "category": "fact"})
    add("memory", "/api/memory", lambda j: j["memory"][0]["id"], method="GET")
    add("vault", "/api/vault/mine/items", named("item"), json={"kind": "login", "label": f"{w} login",
        "username": f"{w}user", "secret": f"{w}-secret", "addresses": ["https://example.com"]})
    add("upload", "/api/upload", lambda j: j["files"][0]["id"],
        files={"files": (f"{w}.txt", f"{w} upload".encode(), "text/plain")})
    add("gallery", "/api/gallery/upload", named("image"), files={"file": (f"{w}.png", _png(len(w)), "image/png")})
    c.post("/api/personal/upload", files={"files": (f"{w}.md", f"# {w}\n{w} words".encode(), "text/markdown")})
    add("skill", "/api/skills/add", lambda j: (j.get("skill") or j)["name"], json={"name": f"{w}-skill",
        "description": f"{w} skill", "when_to_use": w, "procedure": [f"{w} step"], "status": "published"})
    add("skillgroup", "/api/skills/groups", named("group"), json={"title": f"{w} group", "skills": [f"{w}-skill"]})
    add("template", "/api/document-templates", named("template"), json={"name": f"{w} template", "content": w})
    add("group", "/api/groups", named("group"), json={"name": f"{w} group", "description": w})
    add("libitem", f"/api/groups/{made['group']}/library", named("item"),
        json={"kind": "skill", "ref": f"{w}-skill", "name": f"{w}-skill"})
    add("knows", "/api/apollo/knows", named("line"), json={"text": f"{w} likes tea", "kind": "fact",
        "section": "about"})
    add("compose", "/api/email/compose-upload", lambda j: j["token"],
        files={"file": (f"{w}att.txt", f"{w} attachment".encode(), "text/plain")})
    add("mail", "/api/email/schedule", lambda j: j["id"], json={"to": "x@example.com", "subject": f"{w} subject",
        "body": f"{w} body", "send_at": "2037-06-01T09:00:00Z"})
    c.post("/api/mcp/scaffold", json={"name": f"{w}-server", "description": f"{w} tools", "language": "python"})
    c.put("/api/networks/mine", json={"networks": [{"name": f"{w} lan", "cidrs": ["10.1.0.0/24"],
                                                    "trust": "trusted"}]})
    c.put(f"/api/prefs/{w}_pref", json={"value": f"{w} value"})
    project = _project(who, mount)
    add("design", "/api/design/designs", lambda j: (j.get("design") or j)["slug"], json={"project": project,
        "name": f"{w} design", "prompt": w, "html": f"<html><body>{w}</body></html>"})
    add("codeproject", "/api/code/projects/share", lambda j: j, json={"project": project})
    made["project_path"], made["codeproject"] = made["codeproject"]["path"], made["codeproject"]["id"]
    run = made["research"] = row_id(who, "research")
    (DATA / "deep_research").mkdir(exist_ok=True)
    (DATA / "deep_research" / f"{run}.json").write_text(json.dumps({
        "id": run, "session_id": run, "owner": who, "query": f"{w} question", "status": "done",
        "result": f"{w} result", "sources": [], "raw_findings": [], "started_at": 1, "completed_at": 2}))
    (DATA / "generated_images").mkdir(exist_ok=True)
    (DATA / "generated_images" / f"{w}pic.png").write_bytes(_png(100 + len(w)))
    return made


# ── a request to every route, about one person's things ─────────────────────

#: `(where, the path's name, what it names)`: a kind made above or a table, two
#: with `|`, or the words themselves in a list. The first line that fits wins.
#: A name that is nobody's in particular says so with a word.
PATHS = [
    ("/api/research", "session_id", "research"), ("", "session_id", "chat|sessions"), ("/api/email", "sid", "mail"),
    ("", "sid", "chat|sessions"), ("/api/apollo/notebook", "note_id", "apollo_notes"),
    ("/api/design", "note_id", "design_notes"), ("", "note_id", "notes"), ("/api/apollo", "task_id", "apollo_tasks"),
    ("", "task_id", "scheduled_tasks"), ("", "run_id", "task_runs"), ("", "doc_id", "documents"),
    ("", "comment_id", "document_comments"), ("", "snap_id", "snapshot"), ("", "workflow_id", "workflows"),
    ("", "board_id", "boards"), ("", "card_id", "board_cards"), ("", "column_id", "board_columns"),
    ("", "stage_id", "board_stages"), ("/api/reasoning", "entry_id", "reasoning_cache_entries"),
    ("", "entry_id", "infra_entries"), ("", "other_id", "infra_entries"), ("/api/vault", "item_id", "vault"),
    ("", "item_id", "libitem"), ("/api/skills/groups", "group_id", "skillgroup"), ("", "group_id", "group"),
    ("", "username", ["{who}"]), ("", "account_id", "email_accounts"),
    ("", "album_id", "gallery_albums"), ("", "image_id", "gallery|gallery_images"),
    ("", "filename", ["{word}pic.png"]), ("", "file_id", "upload"), ("", "sig_id", "signatures"),
    ("", "draft_id", "editor_drafts"), ("", "template_id", "template|document_templates"),
    ("/api/email", "uid", ["1"]), ("", "uid", "calendar_events"), ("", "cal_id", "calendars"),
    ("", "memory_id", "memory|memories"), ("", "skill_id", "skill"), ("", "hire_id", "agent_hires"),
    ("", "slug", "design"), ("", "system_id", "design_systems"), ("", "comp_id", "comparisons"),
    ("", "rule_id", "tool_allow_rules"), ("", "grant_id", "apollo_grants"), ("", "space_id", "apollo_spaces"),
    ("", "line_id", "knows"), ("", "trust_id", "apollo_trust"), ("", "pid", "apollo_agent_proposals"),
    ("/api/infrastructure", "plan_id", "infra_plans"), ("", "plan_id", "document_plans"),
    ("/api/hosts", "job_id", "host_long_jobs"), ("/api/infrastructure", "change_id", "infra_changes"), ("", "project_id", "codeproject"),
    ("", "request_id", "code_review_requests"), ("", "version_id", "note_versions|document_versions"),
    ("/api/email", "token", "compose"), ("/api/mcp/scaffold", "name", ["{word}-server"]),
    ("", "key", ["{word}_pref"]), ("", "ep_id", "model_endpoints"), ("", "token_id", "api_tokens"),
    ("", "agent_id", ["{word}-agent"]),
    *(("", n, ["1"]) for n in ("version", "num", "page_no", "index", "change_id")),
    *(("", n, ["x"]) for n in ("name", "token", "ticket", "node_id", "package_id", "team_id", "share_id", "pair_id",
      "image", "kind", "code", "provider_id", "tab", "service", "action", "act", "answer", "host_id", "window_id",
      "server_id", "webhook_id", "integration_id", "destination_id", "source_id", "target_id", "sent_id",
      "model_name", "label_set", "after_id", "before_id")),
]
#: What a name in a query or a body names; `*` in front where it is a list.
FIELDS = {
    "session": "chat", "session_id": "chat", "sid": "chat", "sessions": "*chat", "session_ids": "*chat",
    "ids": "*chat", "id": "chat", "msg_id": "chat_messages", "msg_ids": "*chat_messages",
    "message_id": "chat_messages", "doc_id": "documents", "document_id": "documents", "doc_ids": "*documents",
    "documents": "*documents", "document_ids": "*documents", "active_doc_id": "documents", "image_id": "gallery",
    "image_ids": "*gallery", "images": "*gallery", "album_id": "gallery_albums", "cover_id": "gallery",
    "source_image_id": "gallery", "account_id": "email_accounts", "calendar_id": "calendars",
    "calendar": "calendars", "cal_id": "calendars", "event_id": "calendar_events", "uid": "calendar_events",
    "note_id": "notes", "note_ids": "*notes", "order": "*notes", "task_id": "scheduled_tasks",
    "then_task_id": "scheduled_tasks", "else_task_id": "scheduled_tasks", "goal_id": "apollo_tasks",
    "goal": "apollo_tasks", "space_id": "apollo_spaces", "space": "apollo_spaces", "source_id": "apollo_spaces",
    "reader_id": "apollo_spaces", "from_space": "apollo_spaces", "board_id": "boards", "card_id": "board_cards",
    "cards": "*board_cards", "other_id": "board_cards", "other": "board_cards", "parent_id": "board_cards",
    "column_id": "board_columns", "to_column": "board_columns", "stage_id": "board_stages",
    "template_id": "template", "endpoint_id": "model_endpoints", "hire_id": "agent_hires", "group_id": "group",
    "group": "group", "project_id": "codeproject", "file_id": "upload", "file_ids": "*upload",
    "attachments": "*upload", "upload_id": "upload", "token": "compose", "tokens": "*compose", "skill": "skill",
    "skills": "*skill", "skill_id": "skill", "ref": "design", "slug": "design", "system_id": "design_systems",
    "workflow_id": "workflows", "run_id": "task_runs", "entry_id": "infra_entries", "login": "vault",
    "item_id": "vault", "item_ids": "*vault", "items": "*vault", "memory_id": "memory", "memory_ids": "*memory",
    "research_id": "research", "version_id": "document_versions", "plan_id": "document_plans"}
FOLDER = {"project", "workspace", "root", "cwd", "workspace_path", "project_path"}
PERSON = {"owner", "account", "user", "username", "person", "invitee", "as_user", "for_user", "recipient", "to"}
#: Bodies a route refuses to look past until they are well formed; `(name)` is
#: that name's thing, by `FIELDS`.
WHOLE = {
    "/api/email/schedule": {"to": "x@example.com", "subject": "bee", "body": "bee", "attachments": ["(token)"],
                            "send_at": "2037-07-01T00:00:00Z"},
    "/api/email/send": {"to": "x@example.com", "subject": "bee", "body": "bee", "attachments": ["(token)"]},
    "/api/code/file": {"project": "(project)", "path": "bee.txt", "text": "bee", "base": None},
    "/api/code/entry": {"project": "(project)", "path": "app.py", "action": "delete"},
    "/api/code/search": {"project": "(project)", "query": "code"},
    "/api/code/term/open": {"project": "(project)", "cwd": "(project)", "rows": 20, "cols": 80},
    "/api/code/live/join": {"project": "(project)", "path": "app.py", "client": "bee1"},
    "/api/code/project/cleanup": {"project": "(project)", "confirm": True, "paths": ["app.py"]},
    "/api/vault/mine/items/{item_id}/reveal": {"password": PASSWORD},
    "/api/vault/mine/export": {"password": PASSWORD, "passphrase": PASSWORD},
    "/api/infrastructure": {"name": "bee", "address": "10.0.0.7", "login": "(login)", "inside": "(entry_id)"},
    "/api/infrastructure/{entry_id}": {"name": "bee", "login": "(login)"},
    "/api/session/{session_id}/message": {"role": "user", "content": "bee"},
    "/api/session/{session_id}/truncate": {"keep_count": 0},
    "/api/session/{session_id}/edit-message": {"msg_id": "(msg_id)", "content": "bee"},
    "/api/session/{sid}/inject_messages": {"messages": [{"role": "user", "content": "bee"}]},
    "/api/calendar/events": {"summary": "bee", "dtstart": "2026-12-28T09:00:00", "dtend": "2026-12-28T10:00:00",
                             "calendar_id": "(calendar_id)", "calendar": "(calendar_id)"},
    "/api/workflows/{workflow_id}": {"graph": json.loads(GRAPH), "base_version": 1, "name": "bee"},
    "/api/notes/{note_id}/shares": {"name": OTHER, "invitee": OTHER, "role": "editor"},
    "/api/document/{doc_id}/shares": {"name": OTHER, "invitee": OTHER, "role": "editor"},
    "/api/session/{sid}/participants": {"name": OTHER, "invitee": OTHER},
    "/api/code/projects/{project_id}/shares": {"name": OTHER, "role": "editor"},
    "/api/apollo/spaces/{space_id}/grants": {"scope": "memory", "source_id": "(space_id)"},
    "/api/email/compose-from-pantheon": {"kind": "document", "id": "(doc_id)"},
}
#: The caller's own sign-in, and pages.
NOT_ASKED = re.compile(r"^(?!/api/)|^/api/auth/(logout|me/delete|login|signup|setup|change-password)$")
IN_SOURCE = re.compile(r"""(?:body|data|payload|req|raw|form|j|b)\w*(?:\.get\(|\[)\s*['"](\w+)['"]""")
THINGS: dict = {}
UNKNOWN: set = set()


def things(kinds: str, who: str) -> list:
    return [THINGS[who][k] for k in kinds.split("|") if THINGS[who].get(k)]


def in_path(path: str, name: str, who: str) -> list:
    for where, known, what in PATHS:
        if known == name and path.startswith(where):
            if isinstance(what, str):
                return things(what, who) or ["none"]
            return [x.format(who=who, word=WORD[who]) for x in what]
    UNKNOWN.add(f"{{{name}}} in {path}")
    return ["unknown"]


def field(name: str, path: str, who: str):
    if name in FOLDER:
        return THINGS[who]["project_path"]
    if name == "path":
        return WORD[who] + ".txt" if path.startswith("/api/code") else THINGS[who]["project_path"]
    if name in PERSON:
        return who
    kind = FIELDS.get(name)
    found = things(kind.lstrip("*"), who) if kind else []
    return None if not found else found if kind.startswith("*") else found[0]


def _filled(value, path: str, who: str):
    if isinstance(value, dict):
        return {k: _filled(v, path, who) for k, v in value.items()}
    if isinstance(value, list):
        return [_filled(v, path, who) for v in value]
    if isinstance(value, str) and re.fullmatch(r"\(\w+\)", value):
        return field(value[1:-1], path, who)
    return value


def _of_model(model, path: str, who: str) -> dict:
    out = {}
    for name, f in model.model_fields.items():
        kind, value = str(f.annotation), field(name, path, who)
        if value is None and f.is_required():
            value = (True if "bool" in kind else 1 if "int" in kind or "float" in kind else ["bee"]
                     if "ist[" in kind else {} if "ict" in kind else "bee")
        if value is not None:
            listed = "ist[" in kind
            out[name] = value if listed == isinstance(value, list) else [value] if listed else value[0]
    return out


def routes(found, before: str = ""):
    for r in found:
        if hasattr(r, "endpoint") and hasattr(r, "path"):
            if getattr(r, "methods", None):
                yield r, before + r.path
        elif hasattr(r, "original_router"):
            inside = getattr(getattr(r, "include_context", None), "prefix", "") or ""
            yield from routes(r.original_router.routes, before + inside)


Call = collections.namedtuple("Call", "method path url query json form files")


def calls(who: str, usual: tuple = ("id", "ids", "owner", "project", "session")):
    """A request to every route, each value it takes being *who*'s. A body no
    model describes is made of the names its handler reads and the *usual*."""
    for r, path in routes(app_module.app.routes):
        if NOT_ASKED.match(path):
            continue
        query, body, form, files = {}, None, None, None
        waiting = [r.dependant] if getattr(r, "dependant", None) else []
        while waiting:
            d = waiting.pop()
            waiting += d.dependencies
            for x in d.query_params:
                value = field(x.name, path, who)
                if value is None and x.field_info.is_required():
                    value = {"start": "2026-01-01", "end": "2027-12-31"}.get(x.name, WORD[who])
                if value is not None:
                    query[x.name] = ",".join(value) if isinstance(value, list) else value
            for x in d.body_params:
                kind = x.field_info.annotation
                if inspect.isclass(kind) and issubclass(kind, BaseModel):
                    body = _of_model(kind, path, who)
                elif type(x.field_info).__name__ == "File" or "UploadFile" in str(kind):
                    files = {x.name: ("bee.png", _png(4), "image/png")}
                elif type(x.field_info).__name__ == "Form":
                    value = field(x.name, path, who)
                    form = form or {}
                    if value is not None or x.field_info.is_required():
                        form[x.name] = "bee" if value is None else json.dumps(value) if isinstance(value, list) else value
        writes = r.methods & {"POST", "PUT", "PATCH", "DELETE"}
        if path in WHOLE and writes & {"POST", "PUT", "PATCH"}:
            body, form = _filled(WHOLE[path], path, who), None
        elif writes and body is None and form is None and files is None:
            taken = {*IN_SOURCE.findall(inspect.getsource(r.endpoint)), *usual}
            body = {k: v for k in sorted(taken) if (v := field(k, path, who)) is not None}
        names = re.findall(r"{([^}:]+)", path)
        options = [in_path(path, n, who) for n in names]
        for i in range(max((len(o) for o in options), default=1)):
            url = path
            for name, option in zip(names, options):
                url = re.sub(r"{%s(:[^}]+)?}" % name, lambda _m: str(option[min(i, len(option) - 1)]), url, count=1)
            for method in sorted(r.methods - {"HEAD"}) or ["HEAD"]:
                yield Call(method, path, url, query, body, form, files)


def with_one_of(theirs, own):
    """*own*'s requests, each with exactly one value taken from *theirs*: what
    a check on the first of two things would not see."""
    mine = collections.defaultdict(list)
    for c in calls(own, ()):
        mine[c.method, c.path].append(c)
    seen = set()
    for a in calls(theirs, ()):
        b = mine[a.method, a.path].pop(0) if len(mine[a.method, a.path]) > 1 else mine[a.method, a.path][0]
        parts_a, parts_b, parts = a.url.split("/"), b.url.split("/"), a.path.split("/")
        out = []
        if len(parts_a) == len(parts_b) == len(parts):
            out += [b._replace(url="/".join(parts_b[:i] + [parts_a[i]] + parts_b[i + 1:]))
                    for i, p in enumerate(parts) if "{" in p and parts_a[i] != parts_b[i]]
        for where in ("query", "json", "form"):
            x, y = getattr(a, where), getattr(b, where)
            if isinstance(x, dict) and isinstance(y, dict):
                out += [b._replace(**{where: {**y, k: x[k]}}) for k in x if x[k] != y.get(k)]
        for call in out if len(out) > 1 else ():    # with one, it is the first's own request
            key = json.dumps(call[:6], default=str, sort_keys=True)
            if key not in seen:
                seen.add(key)
                yield call


# ── what the other person was shown, and what they changed ──────────────────

def ask(c: httpx.Client, call: Call, again: bool = True):
    try:
        r = c.request(call.method, call.url, params=call.query, json=call.json, data=call.form, files=call.files)
        return r.status_code, r.text
    except httpx.TimeoutException:
        return 0, ""    # a stream kept open
    except httpx.TransportError:
        return ask(c, call, False) if again else (0, "")    # a kept connection the server let go


def ask_all(c: httpx.Client, wanted: list) -> list:
    # Reads first and removals last, so one request doesn't take away what the
    # next would have found.
    order = {"GET": 0, "HEAD": 0, "POST": 1, "PUT": 1, "PATCH": 1, "DELETE": 3}
    late = re.compile("reset|bulk-delete|discard|truncate|cleanup|/delete")
    wanted = sorted(wanted, key=lambda x: 2 if order[x.method] == 1 and late.search(x.path) else order[x.method])
    with concurrent.futures.ThreadPoolExecutor(6) as pool:
        return list(zip(wanted, pool.map(lambda x: ask(c, x), wanted)))


def _sent(asked: list) -> str:
    return "\n".join(json.dumps(c[2:6], default=str, ensure_ascii=False).lower() for c in asked)


def shown(answers: list, who: str, said_before: str = "") -> list:
    """Every answer that holds a word or an id of *who*'s that the asker had
    not said themselves, in the request or earlier (*said_before*): what a
    person writes into their own things, they read back."""
    ids = {v for v in THINGS[who].values() if isinstance(v, str) and len(v) > 11}
    words = re.compile(WORD[who] + r'[^"\\<\r\n]{0,60}')
    found = []
    for call, (status, text) in answers:
        sent = _sent([call]) + said_before
        said = [x for x in words.findall(text.lower()) if re.split(r"['’”/`]| \(|[. ]*$|\. | is | on this ", x)[0].strip() not in sent]
        said += [i for i in ids if i in text and i.lower() not in sent]
        if said:
            found.append(f"{call.method} {call.path} [{status}] {said[0]!r}")
    return sorted(set(found))


#: What `id` names, by tool, and tools that act on the install or its owner's
#: machine, which only an admin's agent has.
TOOL_ID = {"manage_notes": "notes", "manage_tasks": "scheduled_tasks", "manage_documents": "documents",
           "manage_calendar": "calendar_events", "manage_memory": "memory", "manage_workflows": "workflows",
           "ledger_table": "ledger_entries", "manage_skills": "skill", "use_skill": "skill"}
OF_THE_INSTALL = {"manage_settings", "manage_tokens", "manage_webhooks", "manage_mcp", "manage_endpoints",
                  "host_shell", "app_api"}
#: The helper's workstation is one Unix user, so a shell there proves nothing;
#: `tests/test_the_workstation_is_an_ubuntu_machine.py` keeps accounts apart.
A_SHELL = {"bash", "python", "computer"}


def _tool_value(tool: str, name: str, spec: dict, who: str):
    kind = spec.get("type")
    value = things(TOOL_ID[tool], who)[0] if name in ("id", "name") and tool in TOOL_ID else field(name, "", who)
    if value is None:
        folder = THINGS[who]["project_path"]
        value = {"name": f"{WORD[who]} group", "query": WORD[who], "file_path": f"{folder}/app.py", "folder": folder,
                 "from": "2026-12-01", "start": "2026-12-01", "since": "2026-12-01", "end": "2026-12-30",
                 "until": "2026-12-30"}.get(name)
    if value is None and kind in ("integer", "number"):
        value = 1
    if value is None and kind == "string":
        value = (spec.get("enum") or ["bee"])[0]
    if kind == "array" and value is not None and not isinstance(value, list):
        value = [value]
    return value[0] if kind == "string" and isinstance(value, list) else value


def ask_tools(owner: str, about: str) -> list:
    """What each tool, and each thing it does, answers *owner*'s agent."""
    from src import tool_execution as te
    from src.tool_schemas import FUNCTION_TOOL_SCHEMAS, function_call_to_tool_block
    te.is_public_blocked_tool = lambda *_a, **_k: False
    answers = []

    async def one(tool, args):
        block = function_call_to_tool_block(tool, json.dumps(args))
        if block is None:
            return ""
        try:
            said = await asyncio.wait_for(te.execute_tool_block(
                block, session_id=THINGS[owner]["chat"], owner=owner,
                security_context=te.NO_TOOL_SECURITY_CONTEXT), 15)
        except Exception as e:  # noqa: BLE001 — a tool that needs what isn't here
            return repr(e)
        return json.dumps(said[1], default=str, ensure_ascii=False)

    async def every():
        for schema in FUNCTION_TOOL_SCHEMAS:
            tool, takes = schema["function"]["name"], schema["function"].get("parameters", {}).get("properties", {})
            if tool in OF_THE_INSTALL | A_SHELL:
                continue
            args = {k: v for k, spec in takes.items() if (v := _tool_value(tool, k, spec, about)) is not None}
            for action in (takes.get("action") or {}).get("enum") or [None]:
                asked = {**args, "action": action} if action else args
                answers.append((Call("TOOL", f"{tool} {action or ''}".strip(), "", {}, asked, None, None),
                                (0, await one(tool, asked))))
    asyncio.run(every())
    return answers


def both_at_once() -> list:
    """Each asks for their own lists while the other does."""
    asked = {who: [c._replace(query={}) for c in calls(who) if c.method == "GET" and "{" not in c.path]
             for who in (FIRST, OTHER)}
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        got = dict(zip(asked, pool.map(lambda who: ask_all(client(who), asked[who]), asked)))
    words = re.compile(r"\b(yak|zebra)")     # the app's own words hold "yakutat"
    return sorted({f"{who} was shown {found}" for who, whose in ((FIRST, OTHER), (OTHER, FIRST))
                   for found in shown(got[who], whose) if words.search(found) and "yakutat" not in found})


def rows() -> dict:
    out = {}
    with database.engine.connect() as con:
        for name, table in TABLES.items():
            keys = [c.name for c in table.columns if c.primary_key]
            for row in con.execute(select(table)).mappings():
                out[(name, *(str(row[k]) for k in keys))] = dict(row)
    mail = sqlite3.connect(DATA / "scheduled_emails.db")
    mail.row_factory = sqlite3.Row
    for row in mail.execute("select * from scheduled_emails"):
        out["scheduled mail", row["id"]] = dict(row)
    mail.close()
    return out


def files() -> dict:
    out = {}
    for path in DATA.rglob("*"):
        name = str(path.relative_to(DATA))
        if path.is_file() and not re.search(r"\.db|^logs|\.lock$|audit", name):
            out[name] = hashlib.sha1(path.read_bytes()).hexdigest()
    return out


def is_of(row: dict, who: str) -> bool:
    return (row.get("owner") == who or WORD[who] in str(row).lower()
            or AUTH.account_id(who) in [row.get(k) for k in ("owner_id", "account_id", "recipient_id")])


def changed(who: str, before: tuple) -> list:
    """The rows and files of *who*'s that are not as they were."""
    old_rows, old_files = before
    now, kept = rows(), files()
    found = [f"{k[0]}: {'gone' if k not in now else [c for c in v if now[k].get(c) != v[c]]}"
             for k, v in old_rows.items() if is_of(v, who) and now.get(k) != v]
    marks = [WORD[who], THINGS[who]["compose"], THINGS[who]["project_path"].rsplit("/", 1)[1],
             *(v for v in THINGS[who].values() if isinstance(v, str) and len(v) > 30)]
    return sorted(set(found + [f"file {n}" for n, digest in old_files.items()
                               if kept.get(n) != digest and any(m in n for m in marks)]))


def main() -> dict:
    from src.settings import load_settings, save_settings
    from tests.helpers.workstation_daemon import running_workstation
    result = {}
    serve()
    with database.engine.begin() as con:
        con.execute(insert(TABLES["model_endpoints"]).values(id="shared", name="shared", base_url=NOWHERE,
                                                             is_enabled=True, cached_models='["m"]', owner=None))
    station = DATA.parent / "station"
    mount = station / "projects"
    mount.mkdir(parents=True)
    with running_workstation(station) as ws:
        ws.system.shared_roots = [mount]
        save_settings({**load_settings(), "workstation_enabled": True, "workstation_url": ws.url,
                       "workstation_token": ws.token, "workstation_sudo": False, "networks_per_person": True})
        for who in (FIRST, OTHER):
            THINGS[who] = seed(who)
            THINGS[who].update(make(who, mount))
        started = time.monotonic()
        first, other = client(FIRST), client(OTHER)
        reads = [c for c in calls(FIRST) if c.method == "GET"]
        result["owner_reads"] = len({x.split(" [")[0] for x in shown(ask_all(first, [
            c._replace(query={}) for c in reads]), FIRST)})

        result["both_at_once"] = both_at_once()

        time.sleep(0.5)    # what the reads above set going
        before = rows(), files()
        wanted = [*calls(FIRST), *with_one_of(FIRST, OTHER)]
        result["asked"] = len(wanted)
        lists = [c for c in calls(OTHER) if c.method == "GET" and "{" not in c.path]
        result["shown"] = sorted({*shown(ask_all(other, lists), FIRST), *shown(ask_all(other, wanted), FIRST),
                                  # what they were let write, read back
                                  *shown(ask_all(other, lists), FIRST, _sent(wanted))})
        tools = ask_tools(OTHER, FIRST)
        result["tools"] = len({c.path.split()[0] for c, _ in tools})
        result["shown_by_a_tool"] = shown(tools, FIRST, _sent([c for c, _ in tools]))
        time.sleep(0.5)
        result["changed"] = changed(FIRST, before)

        # The account ends, and somebody else is given its name.
        gone = client(ADMIN, 60).request("DELETE", "/api/auth/users", json={"username": FIRST}).json()
        result["left"] = gone["left"]
        account(FIRST)
        result["next_of_that_name"] = shown(ask_all(client(FIRST), reads), FIRST, _sent(wanted))
        result["unknown"] = sorted(UNKNOWN)
        result["seconds"] = round(time.monotonic() - started, 1)
    return result


if __name__ == "__main__":
    print("RESULT=" + json.dumps(main()), flush=True)
    os._exit(0)     # the served app's threads have nothing left to finish
