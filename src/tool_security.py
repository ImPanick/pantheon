# SPDX-License-Identifier: AGPL-3.0-or-later
"""Server-side tool safety policy."""

from __future__ import annotations

import logging
from typing import Optional, Set

logger = logging.getLogger(__name__)


# Every tool exposed by the built-in email MCP server
# (mcp_servers/email_server.py). Single source of truth: the fence tags
# (TOOL_TAGS), bare-name dispatch (tool_execution), native-call mapping
# (tool_schemas), and the non-admin blocklist below all derive from this set,
# so a tool added to the email server can't become reachable under its bare
# name without also being blocked for non-admins.
BUILTIN_EMAIL_TOOLS = frozenset({
    "list_email_accounts",
    "list_emails",
    "read_email",
    "search_emails",
    "scan_email_unsubscribes",
    "unsubscribe_email",
    "send_email",
    "reply_to_email",
    "draft_email",
    "draft_email_reply",
    "ai_draft_email_reply",
    "archive_email",
    "delete_email",
    "mark_email_read",
    "bulk_email",
    "download_attachment",
})


# Tools regular/public users must not execute directly. These either expose
# server/runtime access, sensitive user data, external messaging, persistent
# state changes, or generic loopback/integration surfaces. All email tools are
# included (SECURITY.md: email/MCP capabilities are privileged admin
# functionality).
#
# ── `P2-25`: the list stays, and now it says why ────────────────────────────
#
# The row was retitled from *"Prune…"* to *"Document… prune nothing"* because
# an agent that stopped at the title would have pruned, and the safe prune
# count is **zero**. `NON_ADMIN_BLOCKED_REASONS` below carries one sentence per
# name saying **what the tool reaches**, not that it is dangerous — the reader
# who wants to re-litigate an entry needs the reach, because that is the thing
# they have to argue is harmless.
#
# **Why a prune cannot be validated by trying it.** Eleven of these names are
# ALSO in `tool_execution._ADMIN_ONLY_TOOLS`, which is checked **first** and
# refuses with a different sentence. Remove one of those eleven from this set
# and a manual test still shows a refusal — from the other gate — so the change
# looks harmless and is not: what actually moved is what the model is
# *advertised*, because `blocked_tools_for_owner` (this module) and the prompt
# and schema filters read THIS set and not that one. `B533` put both gates and
# their order into `THREAT_MODEL.md` for exactly this reason. The pairing is
# asserted in `tests/test_the_blocklist_says_why.py`, so a prune of either is
# visibly a change to a pair.
#
# `adopt_served_model` is the counter-example that makes the point concrete: it
# is the one model tool this set blocks alone, so pruning it is the one prune in
# that family that really does open something.
#
# The register and the set are held equal by a test rather than by care. The set
# below is untouched (`Law 1`) and remains the gate; the register is documentation
# with a completeness check, and `blocked_tool_reason()` puts it in front of the
# person who hit the wall instead of in a comment only maintainers read
# (`Law 15`).
NON_ADMIN_BLOCKED_TOOLS = BUILTIN_EMAIL_TOOLS | {
    "bash",
    "host_shell",  # `P17-11`: runs on the operator's own machine
    "python",
    "manage_bg_jobs",
    "read_file",
    "write_file",
    "edit_file",
    "apply_patch",
    "grep",
    "glob",
    "ls",
    "get_workspace",
    "search_chats",
    "manage_memory",
    "manage_skills",
    "manage_tasks",
    # `B1878`. With `manage_tasks`, whose `run` it shares: a test run runs a
    # workflow under its owner, as a task run does.
    "manage_workflows",
    "manage_endpoints",
    "manage_mcp",
    "manage_webhooks",
    "manage_tokens",
    # `B995`, the owner's call (`D-2026-10-01-02`): `manage_documents` is NOT
    # here. Every one of its actions reads or writes the caller's own library
    # and nothing else (`_owned_document_query`, `src/document_folders.py`'s
    # `_scoped`), and every delete and every move of more than five things waits
    # for the person's own "Apply the plan" (`B994`). A bearer token still may
    # not have it: see `DELEGATED_CREDENTIAL_ONLY_BLOCKED_TOOLS` below.
    "manage_settings",
    "api_call",
    "app_api",
    "resolve_contact",
    "manage_contact",
    "manage_calendar",
    "vault_search",
    "vault_get",
    "vault_unlock",
    "download_model",
    "serve_model",
    "serve_preset",
    "stop_served_model",
    "cancel_download",
    "adopt_served_model",
    # `P25-03`. On this machine it runs as the app user, beside the process
    # holding every secret, as `bash` does; lifted with `bash` for a person
    # whose tools run in their workstation (`workstation_tools.LIFTED_TOOLS`).
    "git",
    # `P27-07`. On this machine it runs as the app user, as `bash` does; lifted
    # with it for a person whose tools run in their workstation.
    "shell_with_login",
    # `P20-04`. `computer` is deliberately NOT here. What it reaches is the
    # person's own display on the workstation, and who may reach that is
    # `can_use_workstation` — the privilege `P20-02` made for exactly this, off
    # for non-admins until an admin grants it and checked by the tool itself
    # (`workstation_for`). Listing it here would make that grant mean nothing
    # for the one tool that is nothing but the workstation.
}


# One sentence per blocked name: **what it reaches**, in the words someone
# arguing for a prune would have to answer. Grouped the way the set is grouped.
#
# Held equal to `NON_ADMIN_BLOCKED_TOOLS` by
# `tests/test_the_blocklist_says_why.py` — a name added to the set without a
# reason is a red test, not a silent gap.
_EMAIL_TOOL_REASON = (
    "reads or sends the operator's real mail through their configured accounts; "
    "SECURITY.md names email a privileged admin capability"
)

NON_ADMIN_BLOCKED_REASONS: dict = {
    # ── Server and runtime access ──
    "bash": "runs arbitrary commands as the app user on the host",
    "git": "runs git as the app user on the host, in any folder it can reach, and pushes from it",
    "shell_with_login": "runs a command as the app user on the host, with a person's vault logins in it",
    "host_shell": "runs commands on the operator's own machine (`P17-11`)",
    "python": "executes arbitrary Python in the app process's environment",
    "manage_bg_jobs": "lists and kills the shell processes `bash` started",

    # ── The filesystem family. All eight, including the read-only ones: a
    # non-admin who cannot run the shell must not be able to map the host
    # either, which is the same sentence `routes/workspace_routes.py` gives
    # for `GET /api/workspace/browse`.
    "read_file": "reads any file the app user can read, inside the workspace",
    "write_file": "creates or overwrites files on the host filesystem",
    "edit_file": "rewrites existing files on the host filesystem",
    "apply_patch": "applies multi-file diffs to the host filesystem",
    "grep": "searches file CONTENTS across the workspace",
    "glob": "enumerates paths across the workspace",
    "ls": "enumerates directory contents on the host",
    "get_workspace": (
        "discloses the absolute host path of the workspace — the same "
        "disclosure `require_admin` refuses on `GET /api/workspace/browse`. "
        "Not refused to a person whose tools run in their workstation: there it "
        "answers about their own workstation home instead (`B985`)"
    ),

    # ── Other people's data ──
    "search_chats": (
        "searches stored chat transcripts. Owner-scoped, but the filter is "
        "`owner = X OR owner IS NULL` and a null owner means legacy/shared "
        "(`core/database.py`), so this reads the pre-auth and shared "
        "transcripts of an instance that predates its users"
    ),
    "resolve_contact": (
        "**the trap on this list.** It takes an `owner` argument and never "
        "reads it: it searches the server-wide CardDAV address book and the "
        "operator's sent mail. It looks owner-scoped and is not"
    ),
    "manage_contact": "writes to the server-wide CardDAV address book",
    "manage_calendar": "writes to the operator's calendar",
    "vault_search": "searches the credential vault's entry names",
    "vault_get": "describes a stored credential and leads to signing in with it as the server's vault",
    "vault_unlock": "unlocks the credential vault for the process",

    # ── Persistent state and configuration ──
    "manage_memory": "writes the long-term memory every later turn is fed",
    "manage_skills": "writes skill files that are injected into later prompts",
    "manage_tasks": "creates and runs scheduled work under the operator's identity",
    "manage_workflows": (
        "test-runs a workflow, whose steps send and call what they were built to, "
        "and reads its runs' records — `manage_tasks`' run, one tool wider (`B1878`)"
    ),
    # `manage_documents` left this register with `B995` — its reason, made
    # true, is in `DELEGATED_CREDENTIAL_ONLY_BLOCKED_REASONS` below.
    "manage_settings": "writes instance settings, including every limit in `P12`",
    "manage_endpoints": "adds inference endpoints the whole instance then uses",
    "manage_mcp": (
        "registers MCP servers, whose command/arg/env validation is the RCE "
        "control in `FORBIDDEN.md` Part 2"
    ),
    "manage_webhooks": "registers outbound webhook destinations",
    "manage_tokens": "mints API tokens, which are long-lived credentials",

    # ── Generic reach: one tool that can become any of the above ──
    "api_call": (
        "makes arbitrary outbound HTTP requests from the server. Lifted for a "
        "person whose tools run in their workstation, where it reaches only "
        "their own connections and calls them from there (`B1573`)"
    ),
    "app_api": (
        "calls this app's own HTTP API in-process. It carries its own "
        "blocklist (`src/tools/system.py`) because it can otherwise reach "
        "every route the agent is not meant to reach"
    ),

    # ── Model serving: each of these starts or rewires a host process ──
    "download_model": "fetches model weights to the host disk",
    "serve_model": "spawns an inference server process on the host",
    "serve_preset": "spawns an inference server process from a stored preset",
    "stop_served_model": "kills a running inference server process",
    "cancel_download": "aborts another caller's in-flight download",
    "adopt_served_model": (
        "registers an already-running server in `cookbook_state.json` AND adds "
        "it as a chat endpoint. **The one model tool this set blocks alone** — "
        "`_ADMIN_ONLY_TOOLS` does not name it, so unlike its five siblings a "
        "prune here really does open something"
    ),
}

# The sixteen email tools share one reason, and they derive from
# `BUILTIN_EMAIL_TOOLS` rather than being retyped: a tool added to the email
# server is blocked automatically today, and it must acquire a reason
# automatically too, or the register becomes the place the next name goes
# missing.
NON_ADMIN_BLOCKED_REASONS.update(
    {name: _EMAIL_TOOL_REASON for name in sorted(BUILTIN_EMAIL_TOOLS)}
)


# ── `B995`: open to a person, still closed to a token ───────────────────────
#
# Tools a non-admin's own agent may use and a bearer API token (`B70`) may not.
# The token cap is the non-admin policy PLUS this set, so opening a tool to
# people never opens it to the credentials people hand to third parties.
#
# `manage_documents` is the one entry, and the reason is the approval, not the
# reach: its deletes and its big moves wait for the person's "Apply the plan",
# which `apply_plan` reads from the chat's last user message
# (`document_folders.plan_answer`). A token's turn writes that message itself —
# its holder is the one typing — so for a token the yes would be the token's
# own, which is the thing `B70` closed when it stopped a token answering the
# approval it triggered.
DELEGATED_CREDENTIAL_ONLY_BLOCKED_TOOLS = frozenset({"manage_documents", "infra"})

#: Held equal to the set above by `tests/test_the_blocklist_says_why.py`, like
#: the non-admin register.
DELEGATED_CREDENTIAL_ONLY_BLOCKED_REASONS: dict = {
    "manage_documents": (
        "deletes and reorganises the owner's documents once the person answers "
        "\"Apply the plan\" in the chat — and a token's turn would be answering "
        "for them"
    ),
    "infra": (
        "reads the owner's map of their machines, and puts on it what the person "
        "says in the chat — and a token's turn is not the person saying it"
    ),
}

#: Why the `mcp__` namespace is refused wholesale. This rule lives in
#: `is_public_blocked_tool` and NOT in the set, so `blocked_tools_for_owner`
#: does not carry it — the advertisement path compensates out of band by
#: dropping the MCP manager entirely (`agent_loop`). Two enforcement paths,
#: different rules; any refactor touches both.
MCP_NAMESPACE_BLOCK_REASON = (
    "every `mcp__*` tool comes from a server the operator configured, so its "
    "reach is whatever they connected — unknowable from the name, and refused "
    "for non-admins as a namespace rather than one entry at a time"
)


def blocked_tool_reason(tool_name) -> str:
    """Why this tool is refused to a non-admin, in one sentence.

    The register above, resolved for the spellings policy actually sees:
    a bare name, an `mcp__email__*` alias of a built-in email tool, or anything
    else under the `mcp__` prefix. Returns `""` for a name this policy does not
    block, so a caller can tell *"no reason recorded"* from *"not blocked"*
    (`Law 10`).
    """
    if not isinstance(tool_name, str) or not tool_name:
        return ""
    reason = NON_ADMIN_BLOCKED_REASONS.get(tool_name)
    if reason:
        return reason
    if tool_name.startswith("mcp__email__"):
        bare = tool_name[len("mcp__email__"):]
        if bare in BUILTIN_EMAIL_TOOLS:
            return _EMAIL_TOOL_REASON
    if tool_name.startswith("mcp__"):
        return MCP_NAMESPACE_BLOCK_REASON
    return ""


def non_admin_refusal(tool_name: str) -> str:
    """The sentence a non-admin's refused call is answered with (`P2-25`).

    Says that it was refused, **why** — the register's own sentence, from
    `blocked_tool_reason` — and who may do it (`Law 15`). `B1382` lifted it
    out of the dispatcher so the loop's own refusal says the same thing: the
    loop's `tool_blocked` arm answers first for a name `blocked_tools_for_owner`
    put in the turn's cap, and it used to answer *"disabled by the current
    request policy"*, so this sentence was never reached.
    """
    why = blocked_tool_reason(tool_name)
    return (
        f"Tool '{tool_name}' is restricted to admin users on this deployment. "
        + (f"It {why}. " if why else "")
        + "Ask an admin to perform this action or grant the needed permission."
    )


def delegated_credential_refusal(tool_name: str) -> str:
    """The sentence a bearer-token run's refused call is answered with (`B70`).

    One copy (`B1382`, `Law 7`): `ToolRunSecurityContext.decision_for` and the
    loop's own refusal both read it, so a token's run is told the same thing
    whichever of the two answers first.
    """
    return (
        f"Tool '{tool_name}' is not available to API-token callers. "
        "It requires an interactive session."
    )


# Plan mode: the agent may investigate but must not mutate anything. Only these
# read-only/inspection tools stay enabled; everything else (writes, sends,
# manage_*, model serving, MCP, etc.) is blocked. Allowlist rather than blocklist
# so any newly added tool defaults to BLOCKED in plan mode — fail safe.
#
# bash/python are deliberately NOT here: the shell can mutate (write files, hit
# the network) and can't be constrained to read-only at the tool layer, so plan
# mode blocks it outright rather than relying on a prompt to keep it well-behaved.
# Code/file discovery is covered by the dedicated read-only tools below
# (read_file, grep, glob, ls) instead of freestyle shell.
PLAN_MODE_READONLY_TOOLS = {
    "read_file",
    "grep",
    "glob",
    "ls",
    "get_workspace",
    "web_search",
    "web_fetch",
    # `B2595`: every action reads the linked Prometheus or Grafana.
    "telemetry",
    # `B2660`: every action is a diagnose question the host holds to a read.
    "host",
    "search_chats",
    "list_models",
    "list_sessions",
    # Read-only email tools. list_email_accounts must be here because the
    # bare/qualified alias gate in execute_tool_block works both ways: it has
    # a native function schema, so plan mode's schema-derived bare denylist
    # contains it — and without this allowlist entry that bare entry would
    # also block the qualified mcp__email__list_email_accounts call that the
    # MCP read-only filter deliberately allows.
    "list_email_accounts",
    "list_emails",
    "read_email",
    # Explicitly read-only rather than allowed-by-omission: this PR makes
    # every BUILTIN_EMAIL_TOOLS name fence-taggable, so each one must be
    # classified — see the plan-mode partition test in
    # tests/test_email_registry_sync.py.
    "search_emails",
    "scan_email_unsubscribes",
    "list_served_models",
    "list_downloads",
    "list_cached_models",
    "search_hf_models",
    "list_serve_presets",
    "list_cookbook_servers",
    "resolve_contact",
    "chat_with_model",
    "ask_teacher",
    # A planning mode that cannot ask what you meant is planning blind (P6-14).
    # `ask_user` mutates nothing — it pauses and waits for a person — so it
    # belongs here on the same grounds as every other read-only entry.
    "ask_user",
    # `B1737`. Opens or searches skill files and writes nothing (its one
    # side effect is the open counter `manage_skills view` also keeps), so a
    # plan can be written from the procedure for the work it plans.
    "use_skill",
    # `B1755`. Reads the tool register and loads names into the turn's set;
    # writes nothing.
    "find_tools",
    # The owner's Keystone run (2026-12-07): a plan is a task list, and
    # `todowrite` writes only this run's own (`coding_tools._TODO_DIR`) —
    # nothing in the project, so planning can keep one.
    "todowrite",
}


# The agent's tool gate is a DENYLIST: execute_tool_block blocks any tool whose
# name is in `disabled_tools`. Plan mode's policy is the opposite — an allowlist
# (PLAN_MODE_READONLY_TOOLS). To apply an allowlist through a denylist, plan mode
# returns the inverse: every known tool name minus the allowlist.
#
# Known tool names come from FUNCTION_TOOL_SCHEMAS, but that source is imperfect:
# some tools are only XML-invocable (e.g. manage_notes, generate_image) and never
# appear there, and the import can fail outright. Either gap would drop a mutating
# tool from the subtraction and silently leave it enabled. This set is the static
# backstop for both: union it in so known mutators are always subtracted, and so a
# failed import still blocks them (fail closed, never open). Only mutators belong
# here — read-only tools are covered by the allowlist. Keep in sync when adding
# new mutating tools.
_PLAN_MODE_KNOWN_MUTATORS = {
    "write_file", "edit_file", "apply_patch",
    "create_document", "edit_document", "update_document",
    "suggest_document", "manage_documents", "create_session", "manage_session",
    "send_to_session", "pipeline", "manage_memory", "manage_skills",
    "manage_tasks", "manage_workflows", "manage_notes", "ledger_table", "manage_endpoints", "manage_mcp",
    "manage_webhooks", "manage_tokens", "manage_settings", "manage_contact",
    "manage_calendar", "api_call", "app_api", "ui_control",
    "send_email", "reply_to_email", "bulk_email", "delete_email",
    "archive_email", "mark_email_read", "unsubscribe_email",
    # The draft tools create documents and download_attachment writes to
    # disk — mutating. They have no native schemas (yet), so without these
    # static entries plan-mode safety for their bare fence tags would depend
    # entirely on the MCP read-only inventory being present and current.
    "draft_email", "draft_email_reply", "ai_draft_email_reply",
    "download_attachment",
    "download_model", "serve_model",
    "stop_served_model", "cancel_download", "adopt_served_model", "serve_preset",
    "generate_image", "edit_image", "trigger_research", "manage_research",
    # Shell is never read-only-safe; block it explicitly so it stays out of plan
    # mode even if the schema list fails to load.
    "bash", "python",
    # Controls shell processes (kill); plan mode can't run bash anyway.
    "manage_bg_jobs",
    # `P25-05`. A browser clicks and types into the world.
    "agent_browser",
    # `P16-20`. A scan reaches out across the network; plan mode is read-only.
    # Its `list` only looks, but the allowlist is by tool name, as for `computer`.
    "network",
    # `B2722`. Adds to and changes the person's map. Its list, show and check
    # only read, but the allowlist is by tool name, as for `computer`.
    "infra",
    # `P25-03`. Commits, pulls and pushes. Its status, diff and log only
    # read, but the allowlist is by tool name, as for `computer`.
    "git",
    # `P27-07`. A shell command, signed in.
    "shell_with_login",
    # `P20-04`. A click on a desktop can do anything a shell can. Its
    # `screenshot` action only looks, but plan mode's allowlist is by tool
    # name, so the whole tool stays out rather than trusting the action.
    "computer",
}


# ── Feature flags, made real (`H05`) ────────────────────────────────────────
#
# `DEFAULT_FEATURES` has eight switches. Before this, **seven of them did
# nothing**: `load_features()` had three callers and all three were read-write
# plumbing, so no server-side code branched on any flag. Enforcement was
# entirely client-side — `static/app.js` hid four elements — which meant an
# admin who turned off Deep Research got a success response, the toggle stayed
# off, and the feature was still there. **And the agent could call the tool
# regardless**, which is the half that matters: a flag the model does not honour
# is not a control, it is a label.
#
# THIS IS A DENYLIST CONTRIBUTOR, NOT A SECOND GATE.
#
# `execute_tool_block` already blocks anything in `disabled_tools`, and
# `plan_mode_disabled_tools()` above is the precedent for computing that set
# from a policy rather than storing it. A second enforcement path would be a
# second thing that can disagree with the first (`Law 14`), so this returns
# names into the same set and inherits its tests, its cache key and its
# fail-closed behaviour.
#
# `sensitive_filter` is deliberately absent from this map and that is not an
# oversight. It is a DISPLAY filter — it redacts what is shown, it does not
# remove a capability — so there is no tool whose absence would implement it.
# Mapping it to something would be inventing a meaning the switch never had.
_FEATURE_TOOLS: dict = {
    "web_search": {"web_search"},
    "web_fetch": {"web_fetch"},
    "deep_research": {"trigger_research", "manage_research"},
    "memory": {"manage_memory"},
    "document_editor": {
        "create_document", "edit_document", "update_document",
        "suggest_document", "manage_documents",
    },
    "rag": {"manage_rag"},  # see _FEATURE_NOTES
    "gallery": {"generate_image", "edit_image"},
}
# `B1488`. The Tools entries with a switch for everyone and agent tools of their
# own — Calendar, Email, Notes, Tasks — take the tools their person's switch
# takes (`tool_privileges.TOOL_PRIVILEGES`, the one list), so the two columns
# can never withhold different sets.
from src.tool_privileges import feature_tools as _tool_entry_feature_tools  # noqa: E402

_FEATURE_TOOLS.update(_tool_entry_feature_tools())

# Why a flag maps to nothing, written down rather than left as an empty set for
# the next reader to guess at.
_FEATURE_NOTES = {
    "rag": (
        "Retrieval proper is not a tool the model calls — it is context "
        "assembled before the turn, and turning that off is a check at the "
        "retrieval site, not a name in a denylist. That half is still honoured "
        "there and in the routes. `B66` added the half that does belong here: "
        "`manage_rag` IS a tool the model calls, and it writes to and searches "
        "the same store, so a switch that stops retrieval and leaves the agent "
        "free to write to and read the index was never the whole switch."
    ),
    "sensitive_filter": (
        "A display filter, not a capability. It redacts what is shown and "
        "removes nothing the agent can do."
    ),
    # `B1488`. Four Tools entries whose switch for everyone has no agent tool to
    # take; each is still enforced — its door, its routes, its background work.
    "assistant": (
        "The Assistant is a chat and its check-ins, not a tool the model calls: "
        "off holds the check-ins (`tool_privileges.held_by_switch`) and its routes."
    ),
    "compare": (
        "Compare runs the same prompt on several models from its own window; no "
        "agent tool starts one, so off is its door and its routes."
    ),
    "theme": (
        "Theme is the window that edits the look. Off takes that window, not the "
        "look: the applied theme stays, and `ui_control` — which also switches "
        "panels and modes — is not this switch's to take, as it is not the person's."
    ),
    "workbench": (
        "The Workbench's agent-facing work is its workflows, which run as "
        "scheduled tasks: off holds them (`held_by_switch`) and refuses its routes. "
        "`B1878`: and it takes `manage_workflows`, the assistant's door to them."
    ),
}


def feature_disabled_tools(features: Optional[dict] = None) -> Set[str]:
    """Tool names to add to the denylist because their feature is switched off.

    Reads `load_features()` when not given a mapping. Fails **open** on a read
    error and closed on nothing: a features file that will not parse must not
    silently disable half the product, and `load_features` already falls back to
    the defaults on every error it can see.
    """
    if features is None:
        try:
            from src.settings import load_features
            features = load_features()
        except Exception as exc:
            logger.warning("Unable to read feature flags for tool gating: %s", exc)
            return set()
    if not isinstance(features, dict):
        return set()
    blocked: Set[str] = set()
    for flag, names in _FEATURE_TOOLS.items():
        if flag in features and not features.get(flag):
            blocked |= set(names)
    return blocked


# `B1349` (fx11-cap). `image_gen_enabled` is an instance **setting**, not one
# of the eight feature flags, and it had three readers with two different
# defaults: `agent_loop._build_base_prompt` (`False`),
# `routes/chat_routes.py`'s image-session branch (`True`) and
# `mcp_servers/image_gen_server.py`'s own guard (`True`), against a stored
# default of `False` in `src/settings.py`. Only the prompt's copy reached the
# turn's denylist, and it reached a LOCAL copy of it — so measured on `747cda6`
# with the stored default, `_assemble_prompt` was handed 53 names on an
# anonymous turn while the loop's own set held 52, `generate_image` was the one
# that differed, and the native schema list (which filters by the loop's set)
# carried a schema the prompt had just withheld. `H05`'s rule with the
# measurement behind it: a capability the instance has switched off is off for
# the agent too, on every channel.
#
# One definition: `stream_agent_loop` contributes it to the turn's
# `TurnToolAccess` so the prompt, the schemas and the dispatcher read one set,
# and `_build_base_prompt` still asks it for a direct caller.
_SETTING_TOOLS: dict = {
    # (setting, default) -> the tools that cannot work when it is off.
    ("image_gen_enabled", False): frozenset({"generate_image"}),
}


def setting_disabled_tools(get_setting_fn=None) -> Set[str]:
    """Tool names withheld because an instance setting says so.

    `edit_image` is deliberately NOT here. `image_gen_enabled` gates the
    `image_gen` MCP server's `generate_image` (`mcp_servers/image_gen_server.py`
    reads it and refuses), and `_build_base_prompt` has only ever withheld
    `generate_image`; adding its sibling would be a new restriction wearing a
    bug fix's clothes (`Law 1`).

    Fails **open** on a read error, like `feature_disabled_tools`: a settings
    store that will not answer must not silently disable half the product.
    """
    if get_setting_fn is None:
        try:
            from src.settings import get_setting as get_setting_fn
        except Exception as exc:
            logger.warning("Unable to read settings for tool gating: %s", exc)
            return set()
    blocked: Set[str] = set()
    for (key, default), names in _SETTING_TOOLS.items():
        try:
            if not get_setting_fn(key, default):
                blocked |= set(names)
        except Exception as exc:
            logger.warning("Unable to read setting %s for tool gating: %s", key, exc)
    return blocked


def plan_mode_disabled_tools() -> Set[str]:
    """Tool names to add to the denylist in plan mode.

    Plan mode allows only PLAN_MODE_READONLY_TOOLS. The gate is a denylist, so
    return the inverse: every known tool name minus the allowlist. Known names
    come from the function-tool schemas, backstopped by _PLAN_MODE_KNOWN_MUTATORS
    (see above) so XML-only tools and a failed schema import can't leave a mutator
    enabled. MCP tools are handled separately, and **not** by dropping them.

    `P8-41`. This used to read *"the loop drops the MCP manager entirely in
    plan mode"*, and it has not been true for as long as
    `McpManager.plan_mode_blocked_mcp` has existed. The loop KEEPS the manager
    in plan mode and filters it: every tool that is not clearly read-only is
    added to the MCP disabled map (hidden from the schemas and the prompt) and
    its qualified `mcp__<server>__<tool>` name is added to this same denylist,
    so it is refused again at call time. Read-only MCP tools stay callable,
    which is the point — plan mode is for investigating.

    What "clearly read-only" means is `mcp_tool_is_readonly`: the server's own
    `readOnlyHint` / `destructiveHint` annotation where it gives one, and a
    leading-verb heuristic where it does not, failing CLOSED on anything
    ambiguous. The one place that still drops the manager outright is the
    non-admin path — see `MCP_NAMESPACE_BLOCK_REASON` above, which is about a
    different question and is accurate."""
    try:
        # `B1174`. `agent_tools` first is kept by choice (`Law 1`); since
        # `B1118` the three tool modules import in any order, cold or warm
        # (`tests/test_the_tool_modules_import_in_any_order.py`), so this
        # line no longer guards a cycle.
        import src.agent_tools  # noqa: F401
        from src.tool_schemas import FUNCTION_TOOL_SCHEMAS

        all_names = {
            (t.get("function") or {}).get("name")
            for t in FUNCTION_TOOL_SCHEMAS
        }
        all_names.discard(None)
    except Exception as exc:
        logger.warning("Unable to load tool schemas for plan-mode gating: %s", exc)
        all_names = set()
    # Subtract the allowlist from all known tool names (schema-derived plus the
    # static mutator backstop). Fail closed: if the schema import failed above,
    # the backstop alone still blocks known mutators.
    return (all_names | _PLAN_MODE_KNOWN_MUTATORS) - PLAN_MODE_READONLY_TOOLS


def email_tool_policy_names(tool_name: str) -> frozenset:
    """All policy-equivalent spellings of a tool name.

    A bare built-in email tool name and its MCP-qualified mcp__email__<name>
    form dispatch to the same email server tool, but policy sources spell
    them either way — plan mode and the MCP settings toggle write qualified
    names into denylists, chat-level toggles write bare ones. Every gate must
    match against the full alias set, or a call in one spelling slips past a
    denylist entry written in the other. Non-email names alias only to
    themselves.
    """
    if not isinstance(tool_name, str):
        return frozenset((tool_name,))
    if tool_name in BUILTIN_EMAIL_TOOLS:
        return frozenset((tool_name, f"mcp__email__{tool_name}"))
    if tool_name.startswith("mcp__email__"):
        bare = tool_name[len("mcp__email__"):]
        if bare in BUILTIN_EMAIL_TOOLS:
            return frozenset((tool_name, bare))
    return frozenset((tool_name,))


def is_public_blocked_tool(tool_name: Optional[str]) -> bool:
    """Return True when a non-admin/public user must not execute this tool.

    This is a security gate, so it fails CLOSED: a malformed non-string tool
    name can't be matched against the blocklist or the ``mcp__`` namespace, so
    it is treated as blocked rather than silently allowed through. ``None`` /
    empty string means there is no tool to gate.
    """
    if tool_name is None or tool_name == "":
        return False
    if not isinstance(tool_name, str):
        return True
    return tool_name in NON_ADMIN_BLOCKED_TOOLS or tool_name.startswith("mcp__")


def owner_is_admin(owner: Optional[str]) -> bool:
    """Return True for admins.

    `B1271` (`Law 10`): this was `owner_is_admin_or_single_user`, a name kept
    from when an auth-off install's nobody was answered as its owner
    (`AUTH_ENABLED=false`). There is no such install now (`D-2026-10-07-02`
    §2): a single-user install's owner is its first account, which is an
    admin, and is answered as one by name — so the name says what it answers.

    The pre-setup window (no admin created yet) is treated as NON-admin:
    returning True there would hand server-execution tools (``bash``/``python``)
    to any caller before setup completes. The auth middleware already 401s
    ``/api/`` requests pre-setup, so this is defense-in-depth.
    """
    try:
        from src.auth_manager_access import shared_auth_manager  # `P23-07` (`PERF-M-15`)

        auth = shared_auth_manager()
        if not auth.is_configured:
            return False
        return bool(owner and auth.is_admin(owner))
    except Exception as exc:
        logger.warning("Unable to evaluate owner admin status: %s", exc)
        return False


def blocked_tools_for_owner(owner: Optional[str]) -> Set[str]:
    """Tools to hide/disable for this owner under public-user policy."""
    if owner_is_admin(owner):
        return set()
    return set(NON_ADMIN_BLOCKED_TOOLS)


def delegated_credential_blocked_tools() -> Set[str]:
    """Tools an agent run driven by a bearer API token must not reach.

    `B70`. **Deliberately not owner-dependent.** `blocked_tools_for_owner` asks
    whether the OWNER is an admin, and for a token that question is always
    answered yes — minting is an admin-only action, so the empty set comes back
    for every token in existence. A token is a long-lived credential the owner
    hands to a third party, so it is capped at the non-admin policy no matter
    who minted it — and at the tools opened to people because a person answers
    for them (`DELEGATED_CREDENTIAL_ONLY_BLOCKED_TOOLS`, `B995`).
    """
    return set(NON_ADMIN_BLOCKED_TOOLS) | set(DELEGATED_CREDENTIAL_ONLY_BLOCKED_TOOLS)


def is_delegated_credential_blocked_tool(tool_name: Optional[str]) -> bool:
    """`is_public_blocked_tool`, plus the tools only a token is refused (`B995`).

    The call-time half of `delegated_credential_blocked_tools()`: what
    `ToolRunSecurityContext.decision_for` asks for a delegated run, so the cap
    the prompt advertises and the cap the gate enforces are one set.
    """
    if is_public_blocked_tool(tool_name):
        return True
    return isinstance(tool_name, str) and tool_name in DELEGATED_CREDENTIAL_ONLY_BLOCKED_TOOLS
