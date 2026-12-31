# SPDX-License-Identifier: AGPL-3.0-or-later
"""
RAG-based tool selection for agent mode.

Instead of injecting all tool descriptions into the system prompt,
embed them in a ChromaDB collection and retrieve only the top-K
relevant ones per user message.
"""

import logging
import hashlib
import re
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, FrozenSet, Iterable, List, Optional, Sequence, Set, Tuple

from src.embedding_lanes import (
    LANE_CUSTOM,
    LANE_FASTEMBED,
    build_embedding_lanes,
    dedupe_results,
    migrate_legacy_collection,
)

try:
    import numpy as np
except ImportError:
    np = None  # type: ignore

logger = logging.getLogger(__name__)

# Tools that are ALWAYS included regardless of retrieval results.
# Keep this deliberately tiny. Domain tools (web, documents, email,
# cookbook/model serving, files, settings, etc.) are injected by retrieval or
# keyword intent so a trivial agent prompt like "test" does not carry every
# domain's schemas and rules.
ALWAYS_AVAILABLE = frozenset({
    # Memory is ambient — "remember this" can follow any message regardless
    # of topic. Without this, RAG drops it and the agent falls back to
    # app_api /api/memory/add which fails with 422 on first attempt.
    "manage_memory",
    # Ask the user a multiple-choice question for a decision/clarification.
    # Always reachable so the agent can pause and ask at any point.
    "ask_user",
    # Write back to the active plan (tick steps done / revise) during execution.
    "update_plan",
})

# Tools that the Personal Assistant always has access to during scheduled
# check-ins and proactive tasks. `B1372`: pinned in the run's suite plan
# (`agent_loop.plan_turn_tool_suite`'s `pinned_tools`); they were unioned onto a
# top-8 vector retrieval, so a scheduled run's tools depended on whether an
# embedding backend answered.
ASSISTANT_ALWAYS_AVAILABLE = frozenset({
    "list_email_accounts", "list_emails", "read_email", "scan_email_unsubscribes", "unsubscribe_email", "send_email", "reply_to_email",
    "bulk_email", "archive_email", "delete_email", "mark_email_read",
    "manage_calendar", "manage_notes", "manage_tasks",
    "manage_memory", "web_search", "read_file",
    "create_document", "update_document",
    "resolve_contact", "search_chats",
    "api_call",  # For Miniflux/Gitea/Linkding/etc. integrations
    # Core UI control (toggles, open panels, switch model/mode, themes).
    # Always available so vague follow-ups ("now make it playful", "make it
    # darker") that don't repeat a theme/UI keyword still keep the tool in
    # reach — without it the model narrates instead of acting.
    "ui_control",
})

COLLECTION_NAME = "pantheon_tool_index"

# ── Tool description registry ──
# Each tool gets a searchable description that helps retrieval.
# These are richer than the system prompt one-liners — they're for embedding.
BUILTIN_TOOL_DESCRIPTIONS: Dict[str, str] = {
    "bash": "Run shell commands on the server. Install packages, git operations, builds, system info, process management. Prefer a dedicated tool whenever one fits the job (file read/write/edit, search, listing); use bash only for what no dedicated tool covers. Do not use for web lookup/search; use web_search or web_fetch when web tools are available.",
    "python": "Execute Python code for computation, data processing, math, scripting, and parsing. Not for writing code for the user. Prefer a dedicated tool for reading, writing, or searching files; use python only for what no dedicated tool covers. Do not use for web lookup/search; use web_search or web_fetch when web tools are available.",
    "web_search": "Quick single web lookup for a fact, current event, latest/current information, or doc mid-task. Use this instead of bash/curl/python/requests for web searches. NOT for 'research X' / 'do research on X' requests — those are deep-research jobs (use trigger_research). web_search = one query; trigger_research = a full researched report in the sidebar.",
    "web_fetch": "Fetch and read the text content of a specific URL/website the user names (e.g. 'check example.com', 'open this link'). Use when you have a concrete URL; for open-ended lookups use web_search instead.",
    "read_file": "Read a file from disk and return its contents. View source code, config files, logs. Supports an optional line range (offset/limit) for large files.",
    "grep": "Search file CONTENTS for a regex across a directory tree (ripgrep-backed, honours .gitignore). Returns file:line:match. Use to find where code/symbols/strings live — prefer over bash grep.",
    "glob": "Find FILES by glob pattern (e.g. '**/*.py'), newest first. Use to locate files by name/extension — prefer over bash find/ls.",
    "ls": "List a directory's entries (folders then files with sizes). Use to see what's in a folder — prefer over bash ls.",
    "get_workspace": "Return the absolute path of the active workspace folder the user is working in. On Pantheon's own machine file tools are confined to it; when they run in the user's workstation (the answer says so) they start there and it is not a boundary. The shell starts there but is not sandboxed. Call this first when the user refers to 'the project'/'the code'/'this folder' without giving a path, instead of asking them.",
    "write_file": "Write/create or fully rewrite a file ON DISK (source code, configs, project files). Use for new files or full rewrites — NOT create_document (editor panel) and NOT a bash heredoc.",
    "edit_file": "Edit an existing file ON DISK by exact string replacement (fix a bug, change a function). Shows a diff. The tool for changing files on disk — NOT edit_document (editor panel) and NOT bash sed/heredoc.",
    "apply_patch": "Apply a multi-file patch to source files ON DISK. Use for implementation, refactors, and bug fixes where several edits belong together. Workspace-confined and returns a diff. Prefer over bash redirects/heredocs/sed.",
    "todowrite": "Maintain a structured task list for the current coding session. Use for multi-step code work: inspect, edit, test, and mark statuses current.",
    "create_document": "Create a new document in the editor panel. For code, articles, text content longer than 15 lines, unless an already-open document/email draft is the obvious target. If an email compose draft is open, edit that draft instead of creating another document.",
    "edit_document": "Preferred tool for editing an existing document — targeted find-and-replace. Use for any small change: add a function, fix a bug, tweak a section, rename things.",
    "update_document": "Replace the entire active document content. ONLY for full rewrites (>50% changed). Do not use for small edits — use edit_document instead.",
    "suggest_document": "Suggest changes to the active document with explanations. For code review, proofreading, feedback requests.",
    "generate_image": "Generate an AI image from a text prompt. Specify model, size, and quality. Art, illustrations, photos.",
    "chat_with_model": "Send a message to a different AI model. Compare responses, get specialized help, delegate tasks.",
    "ask_teacher": "Ask a more capable model for help with a difficult problem. Escalate complex tasks.",
    "pipeline": "Run a multi-step AI pipeline with multiple models. Chain tasks together in sequence.",
    "list_models": "List all available AI models and their endpoints.",
    "manage_session": "Chat management: rename, archive, delete, or fork chats (the UI calls these 'chats'; internally 'sessions'). Use for 'rename my chats', 'rename this chat', 'archive/delete a chat'.",
    "manage_memory": "Memory management: list, add, edit, delete, or search persistent memories. For facts about the USER (their name, preferences, where they live). NOT for info about ANOTHER person — addresses, phones, emails belonging to a contact go in manage_contact, not memory.",
    # `B1012`: what a container never reaches, not what it reaches on Docker
    # Desktop (the schema's comment in `tool_schemas.py` has the measurement).
    "host_shell": "Run a shell command on the HOST machine, outside the Docker container, through the network agent the operator installed there. Use for anything that must act on the real computer itself — its files beyond what is mounted into the container, its processes and services, its own network configuration (addresses, routes, neighbour table) — which `bash` cannot do because it runs inside the container. Connecting to a service over the network, `bash` can often do itself (on Docker Desktop a container reaches the host and the LAN). Requires the host agent to be configured and shell to be enabled.",
    "computer": "Use the workstation's desktop (an Ubuntu machine with a browser) by looking at its screen and working its mouse and keyboard: take a screenshot, click, double/right/middle click, move, drag, scroll, type text, press keys, wait. Every action returns a screenshot of the result. Use for anything a person does at a computer — clicking through a web page or an app on the workstation, filling a form, changing a setting, checking what something looks like. It also works the person's phone, a real Android device such as a Pixel or a Galaxy (screen: phone): tap, swipe, type, test an app or how a website looks on a phone. Turns the person's VM (virtual machine) on or off and restarts or reboots it. Running commands and editing files is quicker with bash, python and the file tools.",
    "network": "What network the person's workstation is on, and whether it can reach a host: list its interfaces and the person's declared networks (and their trust), or check one host on one port (connected, refused, or no answer; whether it went through the gateway). For workstation connectivity. Use infra for the saved Network map.",
    "host": "Ask one of the person's own machines (a host set up in Settings → Host access) a diagnose question: uptime (elapsed runtime), disk and inode use, memory, processes, failed services, one service's status or journal, errors logged since a time back, kernel warnings, listening ports, interfaces, routes, the clock, Docker containers and one container's logs, ZFS pools, a disk's SMART health, a Proxmox cluster. The host answers from a fixed table; nothing on it changes. Or propose a fix: the exact commands and a check, or one of the host's playbooks (named fixes with fixed commands), which the person approves before they run.",
    "infra": "The person's saved Network map and infrastructure: machines, what runs inside them and the services on them by address and port, by the names they use, whatever the setup: home lab, office, cloud. List it, show one thing and the way in, check that something is up (its port, its page and its health page), and add or change an entry from what the person tells you about their machines. Work out addresses: split a network into subnets, size subnets for a number of machines, find a free IP address. Ask a thing's web API something, and carry out a change across machines as one plan the person approves: set up and deploy a service, open a firewall port, change a rule, restart, move, with a check after and a way back. Say what zones the person drew on their network (a DMZ, a lab, a guest network), and put them in place: which devices move, what the firewall, VLANs and switch ports need. Look on the console of a switch, router or server. For \"is the media server up\", \"check everything\", \"the database moved to another address\".",
    "telemetry": "How the person's servers and network are doing, from the Prometheus, Grafana, InfluxDB, Graphite, Zabbix, Datadog, Elasticsearch or New Relic an admin linked: every host's health (CPU, memory, disks, load, NIC errors, temperature), devices beyond hosts (switches and routers over SNMP, UPSes, server BMCs over IPMI or Redfish, Proxmox, website and ping probes, containers, Kubernetes, databases, GPUs, SMART disks), what is unusual now, PromQL now or over a window, firing alerts, and scrape targets that are down. Read-only.",
    "connections": "List what this agent may sign in to — the logins in the person's vault granted to it, by name, with their addresses and whether each asks first, and the git hosts they keep a token for — or test that a login's address answers. Never shows a password.",
    "shell_with_login": "Run one shell command with logins from the person's vault in its environment ($LOGIN_USER, $LOGIN_PASSWORD, $LOGIN_OTP, $LOGIN_URL, or $LOGIN_<NAME>_… for several) — the agent names the logins and never sees them; output is scrubbed. For APIs and CLIs that need a sign-in: curl, a service's CLI, a database client.",
    "git": "The person's own git, as them, where their shell runs: status, diff, log, branch, commit, pull, push (never forced), clone from https and opening a pull or merge request, one action per call, with their commit identity and their token for the host a command reaches. Use for version control instead of git through bash.",
    "subtask": "Hand one part of the work to a child session in the background, in this project: explore reads and searches and changes nothing, general edits and runs commands with each asked about. Each child's report comes back once. Use to explore a large codebase or do independent parts at once.",
    "debug": "Run the project's program under its debugger, the session the person's Code window shows: set breakpoints (with conditions or log messages), start a launch configuration or a file, continue, step over, into and out, run to a line, read the stack and a frame's variables, evaluate an expression where it stopped, read its output, stop it. Use to find why code misbehaves by watching it run instead of guessing.",
    "code": "The person's Code page in Pantheon: list their projects, open one (their Code page follows you there), list a folder, search the project, see the changes waiting for their review, the language servers' problems now, and the project's tests, run and read back. Use for coding work in one of the person's projects, beside the file tools.",
    "lsp": "The project's language server, the one the person's editor shows: where a name is defined, every place it is used, its type and documentation, who calls a function, a file's or the project's symbols, and a file's errors and warnings now. Read-only; line and column from 1. Use to navigate code by meaning instead of grepping for a name.",
    "agent_browser": "A real web browser — in the person's workstation when they have one, in Pantheon otherwise — which they can watch and take over in the app: open a page, read its text and numbered elements, click, type, press keys, scroll, go back, manage tabs, take a screenshot, sign in with a login from the person's vault without seeing its password, inspect a page's design — colours, fonts, spacing, an element's styles — or the element the person pointed at. For sites that need clicking, logging in or forms, and for \"this page\".",
    "manage_rag": "RAG document index: list indexed files, add or remove a directory, store arbitrary text (add_text), or search the vector store (search). Use add_text to offload a large tool result you must retain and search to get it back, instead of holding it all in context. NOT for durable facts about the user — those go in manage_memory.",
    "manage_skills": "Skill management: add, update, publish, or search reusable skills/presets.",
    # `B1737`. The model's own way to a procedure: read-only, two arguments.
    "use_skill": "Open a skill (a proven step-by-step procedure) by name to follow it, or search the skills — Pantheon's, the person's own and the bundled library — by the kind of work about to start: QA and testing, frontend and web design, accessibility, debugging, research, writing.",
    "manage_tasks": "Scheduled task management: list, create, edit, delete, pause, resume, or run cron tasks — or dry_run one to say what a run would do without running it, or draft_workflow to draft a workflow of several steps that run one after another.",
    # `B1878`.
    "manage_workflows": "Workflows that exist (Automations in the Workbench): list them, show one's steps, start, unchecked steps and destinations, read its last runs step by step, explain why a run's step failed, dry_run, test_run once even while switched off, or export it as a file.",
    "manage_endpoints": "Endpoint management: list, add, delete, enable, or disable model API endpoints.",
    "manage_mcp": "MCP server management: list, add, delete, reconnect servers, or list available tools.",
    "manage_webhooks": "Webhook management: list, add, delete, enable, or disable webhooks.",
    "api_call": "Call a configured API integration by name (Home Assistant, Miniflux, Gitea, Linkding, Jellyfin, RSS reader, git forge, bookmark manager, smart home, or any other registered service). Make a GET/POST/PUT/PATCH/DELETE request to the integration's endpoint path, with an optional JSON body. Use whenever the user asks to query or control one of their connected integrations/services.",
    "manage_tokens": "API token management: list, create, or delete API access tokens.",
    # `B1390` / `D-2026-10-14-01` §4. These three got a schema and a fence
    # tag on the owner's ruling, and a tool with a schema and no sentence here
    # is a tool the retrieval index can never select — `B1357`'s lesson in the
    # other register. The wording says what each one returns, because the
    # difference between `vault_search` and `vault_get` is the whole safety
    # story. `P27`: neither returns a secret now — `vault_get` describes an item
    # and the agent signs in with it by reference.
    "vault_search": "Search the person's vault (Settings → Vault: logins, API keys, tokens such as a GitHub token) and the server's Bitwarden vault if set up. Returns names and the $LOGIN_… variable each becomes in shell_with_login, never a secret. Use first to find a stored token or password to use.",
    "vault_get": "Describe one vault item by name (or bw:<id>) — user name, addresses, whether a password or token is set, never the password or token itself — with a reason. Use it by name in shell_with_login or agent_browser login.",
    "vault_unlock": "Unlock the credential vault with its master password so other vault tools can read it. Only when the person gives the password for this.",
    "manage_documents": "List, read, delete, or tidy documents in the editor panel. action='list' returns clickable rows (most-recent first) so the user can open any doc by clicking. action='read' (aka view/open/get) with document_id returns the content; supports offset=<N> + limit=<N> to page through large docs (response includes next_offset when more remains, so you can keep calling with offset=next_offset). action='delete' with document_id removes a doc (only way to delete); delete and tidy ask the user first, as a plan they approve before apply_plan. Use this for ANY 'show/read/list/open my documents/docs/files/notes' request — never shell or curl. Also organises documents into folders: list_folders, create_folder, rename_folder, move_folder, move (file documents into a folder), remove_folder, reorganise (several steps at once) — sort, tidy, file, group or organise my documents into folders. More than 5 moves at once become a plan the user approves before apply_plan.",
    "manage_research": "List, read/open, or delete saved DEEP RESEARCH results from the Library. action='list' returns clickable [query](#research-<id>) rows (most-recent first). action='read' (aka open/view/get) with id returns the report + sources. action='delete' with id removes it. Use this for ANY 'open/read/find/delete my research / that report / the research on X' request. NOTE: this is for EXISTING research; to START new research use trigger_research.",
    "manage_settings": "Change ANY real app setting (the ones the Settings panel writes) so the user never has to open it: TTS voice/provider/speed, STT, search engine + result count, default/teacher/task/utility/vision/image/research models, image quality, reminder channel (browser/email/ntfy), agent timeout/tool-call budget, and more. action=set with key (friendly aliases ok: voice, 'search engine', 'default model', 'teacher model', 'image quality', 'reminder channel'...) + value; get/list/reset too. Also toggles tools on/off (disable_tool/enable_tool/list_tools). Secrets/API keys are read-only. Use for any 'change my…/set my…/use X for…/turn on…' preference request.",
    "create_session": "Create a new chat with a name and model.",
    "list_sessions": "List all chats with their metadata (the UI calls these 'chats'). Use for 'list my chats', 'rename all my chats' (list first, then manage_session to rename each).",
    "send_to_session": "Send a message to another chat. Cross-chat communication.",
    "search_chats": "Search past session transcripts across chats.",
    # `B1621`.
    "read_chat": "Read one of the user's own past chats through, in order, a page at a time — to summarise or quote a whole conversation.",
    "collab": "Working with other people in Pantheon: the person's groups and their members (make one, add or remove someone, change a role), their notifications and how they hear about them, sharing a document or template with a person or group, what's shared with them, filling a template (an invoice, a letter) into a new document, and their saved signatures.",
    "board": "The person's Kanban boards in Pantheon (Pantheon Boards, part of Apollo): list boards and cards, read a card, file one, move it, claim it, write its plan and notes, tick its checklist, comment, link cards, propose a lead, or hand a card to an Apollo goal; plan an epic with its user stories, and keep sprints (agile) or phases (waterfall).",
    "apollo": "Apollo's tasks, notebook and what it knows about the person: make a task led by a roster agent, ask its one question, keep a note or a stated or inferred fact.",
    "fleet": "An Apollo lead's team: find a roster agent that fits, hand it a sub-task or one question, research the web for ideas and outside facts, or put a decision to the person.",
    "ask_user": "Ask the user a multiple-choice question to get a decision or clarification. Use this when the task is genuinely ambiguous and the answer changes what you do next — pick between approaches, confirm an assumption, choose among options — instead of guessing. Provide a clear `question` and 2-6 `options` (each with a short `label`, optional `description`). To gather several answers at once (plan mode, before a plan), pass `questions`: up to 5, each a `question` with optional `options`. Omit `multi`/keep it false unless the question explicitly permits choosing multiple options. Calling this ENDS your turn: the user sees clickable buttons and their choice arrives as your next message. Don't use it for things you can decide from context or sensible defaults, or for irreversible-action confirmation if a dedicated flow exists.",
    "find_tools": "Find and load a tool that is not in this turn's list: search the whole tool suite by what the job needs (calendar, email, contacts, documents, settings, models, git, MCP servers) or load tools by name.",
    "update_plan": "Write back to the ACTIVE PLAN while executing an approved plan: mark steps done or revise them. After finishing a step call this with the full checklist and that step marked done; when the user asks to change the plan call it with the revised checklist. Always pass the COMPLETE markdown checklist (`- [ ]` / `- [x]`), not a diff. The user's docked plan window updates live. No effect when there is no active plan.",
    "ui_control": "Control the UI and toggle tools on/off. Use this to turn off / turn on / disable / enable individual tools and features: shell (bash), search (web), research, browser, documents, incognito. Open panels (documents library, gallery, email inbox, sessions, notes, memories/brain, skills, settings, forge (formerly cookbook — both are accepted)) via `open_panel <name>`. Use `open_email_reply <uid> <folder> reply <body text>` (or structured body) to open an email reply draft document without sending. USE THIS whenever the user says to write/draft a reply or tells you what to say — opening an empty draft or sending immediately is wrong. Body can continue on subsequent lines for multi-line replies. Also switches between chat/agent modes, changes the current model, applies/creates themes, and moves Apollo's orb to point at something on screen (`show <place>`, with a line range for code).",
    "list_email_accounts": "List configured email accounts and default status. Use before reading or sending mail when the user mentions Gmail, work mail, custom domain mail, another mailbox, or asks to compare/check multiple inboxes.",
    "list_emails": "List emails for a folder/account, newest first, including read messages by default. Shows subject, sender, date, UID, account, and AI summary. Check inbox, find emails needing replies. Supports account from list_email_accounts for Gmail/work/custom mailboxes. For last/latest/newest email, use max_results=1 and unread_only=false.",
    "read_email": "Read the full content of a specific email by UID or Message-ID. View email body, check details. Supports account from list_email_accounts when the UID belongs to a non-default mailbox.",
    "scan_email_unsubscribes": "Scan recent email headers for spam/newsletter unsubscribe candidates. Review-only; returns UIDs, reasons, and mailto/web unsubscribe methods.",
    "unsubscribe_email": "Execute an approved unsubscribe action by UID. Mailto methods are sent/staged; web URL methods return exact browser/web instructions.",
    "send_email": "Send a new email via SMTP. Provide recipient, subject, body, and optional account from list_email_accounts. For replying to a thread use reply_to_email instead.",
    "reply_to_email": "SEND a reply email immediately by UID. Do not use for write/draft/open/start reply requests; use ui_control open_email_reply with body so the user can review. Only use when the user explicitly says to send now. For send requests, use the exact UID and account from latest read_email/list_emails output; never invent UID 1. Threads automatically with In-Reply-To/References, prefixes Re:, marks original as Answered.",
    "archive_email": "Move an email out of the inbox into the Archive folder. Use after handling messages you want to keep but get out of the way.",
    "delete_email": "Delete an email — moves to Trash by default, or expunges permanently with permanent=true.",
    "mark_email_read": "Mark an email as read or unread by toggling the \\Seen flag.",
    "bulk_email": "Perform one action on many emails at once. Use for delete all those, archive these, mark all read, move spam to junk. Takes explicit UIDs from list_emails or all_unread=true. Always pass account for Gmail/work/custom mailbox results.",
    # `P17-06`. THESE FIVE WERE IN `TOOL_TAGS` AND ANNOUNCED NOWHERE THE MODEL
    # COULD SEE THEM. They are dispatchable (`BUILTIN_EMAIL_TOOLS` routes them
    # to `mcp__email__*`), served with full descriptions by
    # `mcp_servers/email_server.py`, and classified in `TOOL_CAPABILITIES` — but
    # they have no `FUNCTION_TOOL_SCHEMAS` entry (deliberately: fenced-channel
    # only), they were in no keyword hint and no `_DOMAIN_TOOL_MAP` domain, the
    # system prompt never names them, and built-in servers are skipped from
    # `get_tool_descriptions_for_prompt` — so the one register that could have
    # surfaced them in agent mode is this one, and it did not. `send_email`'s
    # own schema meanwhile tells the model *"for normal assistant-written mail
    # prefer draft_email so the user reviews it first"*, which is `B66` exactly:
    # the prompt ordering a tool nothing announces. Here the ordered tool is the
    # review-first one and the reachable one sends immediately, so the cost of
    # the gap was borne on the side that matters.
    "draft_email": "Write an email WITHOUT sending it — opens a compose draft in the editor for the user to review, edit and send. This is the default way to write a new email on the user's behalf; only use send_email when they say to send it now.",
    "draft_email_reply": "Write a reply to an existing email WITHOUT sending it — opens a threaded compose draft (In-Reply-To/References set) for the user to review. Use for 'draft a reply', 'write a response'; reply_to_email sends immediately and is for 'send the reply now'.",
    "ai_draft_email_reply": "Generate a reply to an email using the user's configured writing style (Settings > Email) and open it as a draft for review. Use when asked to 'draft a reply in my voice' or to answer a message without dictating the wording.",
    "search_emails": "Search mail by free text across sender, subject and body, walking Inbox, Sent and Archive so older threads are findable. Use for 'find the email about X', 'what did they say about Y'; list_emails only pages one folder newest-first.",
    "download_attachment": "Download an email attachment to local disk and return its path, so it can then be opened with read_file. Use when the user asks about a file that arrived by email.",
    "resolve_contact": "Look up a contact's email address by name. Searches CardDAV address book and sent email history. Use when the user says 'message [name]', 'email [name]', or 'send to [name]' without an email address.",
    "manage_contact": "Save / update / delete / list address-book contacts (CardDAV). Use for info about ANOTHER person — name, email, phone, postal address. Args: action=list|add|update|delete, name, email, phones, address, uid (from list). For 'save this for <person>' / address pastes / phone numbers next to a name, this is the right tool — NOT manage_memory. Do NOT use for facts about the USER ('my name is X'); those are manage_memory.",
    "ledger_table": "The person's ledger table: list, sum (by kind, category, counterparty, account, month or status), add, update, delete or import lines of money — income, expenses, invoices, bills, payroll, transfers, tax. For bookkeeping, what is owed and owing, budgets against spend, and cash-flow; a row of money never goes in a note or a document.",
    "manage_notes": "Create and manage notes and checklists (Google Keep-style). ALWAYS use this for note/todo/checklist/reminder creation — NEVER hit /api/notes via app_api. Accepts natural-language `due_date` like 'tomorrow at 9am' or '11pm today' (parsed in the USER'S timezone). The due_date IS the reminder — it fires a notification at that time, so do NOT also create a calendar event for the same reminder. Set colors, labels, pin, archive. Do NOT use manage_memory for note content.",
    "manage_calendar": "Calendar event management: list, create, update, delete. Each event can carry a tag/category (event_type — work/personal/health/travel/meal/social/admin/other) and importance (low/normal/high/critical). Resolve today/tomorrow using the Current date and time context, then use ISO datetimes in the user's local wall time; supports all-day events. Use rrule only for explicit recurrence; for update_event pass rrule='' to remove repeats. For event reminders/alarms, pass reminder_minutes; this creates the Notes reminder, so do not also call manage_notes for the same reminder.",
    "download_model": "Download a HuggingFace model to a local or remote server. Specify repo_id (e.g. 'Qwen/Qwen3-8B'), optional server host, and optional include filter for specific files.",
    "serve_model": "Start serving a model with vLLM, SGLang, llama.cpp, Ollama, or Diffusers. Give just repo_id to launch by name (a saved preset for it, else a planned first command). A given cmd MUST start with the binary directly — e.g. `vllm serve /mnt/HADES/models/Qwen3.5-397B-A17B-AWQ --port 8003 --tensor-parallel-size 8 …`. NEVER prefix with `cd …`, `source …`, or chain with `&&`/`||` — those get rejected by the validator. The venv activation (env_prefix) and CUDA env are added automatically from the target host's saved settings. For image/inpainting/diffusion use python3 scripts/diffusion_server.py --model <repo> --port 8100. After launch, call list_served_models for readiness/errors and retry suggestions. If serve_model fails with 'Invalid characters in cmd', simplify to the bare binary + args.",
    "list_served_models": "List currently running model servers in the Forge — shows status (loading, ready, idle, error), model name, port, throughput, and serve failure diagnosis/retry suggestions. Use when the user asks 'what's running', 'show my forge', 'show my cookbook', 'which models are up', 'what's serving'.",
    "stop_served_model": "Stop a running model server in the Forge by session ID or model name. Use when the user says 'kill my forge', 'kill my cookbook', 'stop the model', 'kill the serve', 'shut down vLLM', 'cancel the running model'.",
    "tail_serve_output": "Read the actual tmux stderr/traceback of a cookbook serve/download task. Use to debug WHY a task is `crashed`/`error` (compute_89 nvcc mismatch, OOM, missing kernels, wrong attention backend, etc.) so you can call serve_model with adjusted flags. Pass session_id from list_served_models; tail defaults to 300, bump if the error references 'see root cause above'.",
    "list_downloads": "List in-progress HuggingFace model downloads in the Forge. Shows model name, phase, percent, session ID. Use for 'what's downloading', 'show my downloads', 'check download progress'.",
    "cancel_download": "Cancel an in-progress model download by tmux session ID. Use for 'cancel the download', 'stop downloading X', 'kill the download'. Call list_downloads first to get the session_id.",
    "search_hf_models": "Search HuggingFace for models matching a query (e.g. 'qwen 8B', 'flux', 'llama-3 instruct'). Returns ranked repo IDs with sizes and download counts. Use for 'find a model', 'search huggingface for X', 'what models are there for Y'.",
    "list_cached_models": "List models already cached on disk locally or on a remote host. Accepts friendly Forge server names like workstation. Use for 'what models do I have', 'show cached models', 'is X downloaded', 'list my models'. Avoids re-downloading.",
    "list_serve_presets": "List saved Forge serve presets (templates with model+host+port+cmd). Call this BEFORE raw serve_model when the user asks to launch a known model manually.",
    "serve_preset": "Launch a saved Forge serve preset by name. Reuses the exact tmux command + host the user already saved. Use for 'run stable diffusion 3.5', 'serve vllm-qwen', 'start the inpaint model' — preset-name matches the user's UI labels.",
    "adopt_served_model": "Register an existing tmux model server (one started manually or outside the cookbook flow) into Forge tracking AND add it as a chat endpoint. Use when the user (or a previous turn) launched something via ssh+tmux and now wants it visible in the UI, stoppable via stop_served_model, and usable in the model picker.",
    "list_cookbook_servers": "List the cookbook's configured servers (remote GPU boxes + local) and which is the current default. Use this BEFORE download_model/serve_model when the user didn't name a host — to decide where to run, or to ask the user which server when ambiguous. Downloads/serves default to the cookbook's selected server, NOT localhost.",
    "app_api": "Generic loopback to allowed Pantheon internal endpoints. Use this when the user wants something the UI can do but there's no named tool for it. Covers calendar, gallery, library/documents, memory, notes, tasks, settings, research, compare, cookbook GPUs/state — allowed UI buttons hit /api/* endpoints and you can hit them too. Sensitive auth/user/admin/shell paths and host-control Forge mutation routes are blocked; do NOT use app_api for shell commands, package installs, engine rebuilds, or PID signalling. Use named command tooling for shell commands. action='endpoints' with filter=<keyword> lists available endpoints. action='call' takes method+path+body. Hits same routes the UI uses — auth flows free. NOTE: themes are NOT an API endpoint — use the ui_control tool (create_theme / set_theme), not app_api. SESSIONS/CHATS: do NOT use app_api for these — GET /api/sessions returns EMPTY for tool calls (it's owner-filtered and tool calls authenticate as a different identity). EMAIL ACCOUNTS: do NOT use /api/email/accounts via app_api; use list_email_accounts, list_emails, and read_email instead. To list/rename/archive/delete/fork chats use the list_sessions and manage_session tools instead.",
    "edit_image": "Edit an image in the gallery: upscale (increase resolution), remove background (rembg), or harmonize (blend edits). Specify image ID and action.",
    "trigger_research": "Start a deep research job on any topic — appears in the Deep Research sidebar, streams progress, produces a detailed report. Use for 'research X', 'look into Y', 'do deep research on Z', 'investigate'. NOT a scheduled task — it runs now and surfaces in the sidebar.",
    "manage_bg_jobs": "Inspect and control detached background `bash` jobs (the ones started with a `#!bg` marker). action='list' shows this chat's jobs (id/status/age/command); action='output' returns a job's captured output so far (check on a long-running job, or re-read a finished one); action='kill' stops a runaway job by id. Use for 'is the background job done', 'check on that job', 'show the build output', 'kill the background job', 'stop the bg task'. output/kill need a job_id from list.",
}


_schema_description_cache: Optional[Dict[str, str]] = None


def schema_descriptions() -> Dict[str, str]:
    """`{tool: description}` from `FUNCTION_TOOL_SCHEMAS` — the words the model
    itself reads about each tool.

    `B1343`. Cached because `src/tool_schemas.py` and `src/agent_tools/__init__.py`
    import each other, so this is a lazy import by necessity; said out loud on
    failure for the reason `tool_policy.known_tool_names` says it (`B830`): a
    caller reading a short mapping has no other way to know it is short. The
    only caller is `index_builtin_tools`, which runs at warmup or on a request,
    long after imports have settled.
    """
    global _schema_description_cache
    if _schema_description_cache is not None:
        return _schema_description_cache
    out: Dict[str, str] = {}
    try:
        from src.tool_schemas import FUNCTION_TOOL_SCHEMAS
        for schema in FUNCTION_TOOL_SCHEMAS:
            fn = schema.get("function") or {}
            name = fn.get("name")
            if name:
                out[str(name)] = str(fn.get("description") or "")
        _schema_description_cache = out
    except Exception as exc:
        logger.warning(
            "tool_index: FUNCTION_TOOL_SCHEMAS unavailable, indexing the retrieval "
            "descriptions alone (%s)", exc)
    return out


def builtin_index_text(name: str, schema_desc: Optional[Dict[str, str]] = None) -> str:
    """The text retrieval embeds for one built-in tool.

    `B1343`. A built-in tool's description existed in **three** places for three
    audiences — `agent_loop.TOOL_SECTIONS` (the fenced prompt),
    `tool_schemas.FUNCTION_TOOL_SCHEMAS` (the native schema a model reads) and
    `BUILTIN_TOOL_DESCRIPTIONS` above (the text embedded for retrieval) — and
    nothing tied any of the three to any other, so `B1327` could change what the
    model reads about `ask_user` and leave the index describing the old one.

    The row left the decision open ("whether retrieval should read the schema
    description rather than a third copy"). It reads **both**, schema first: the
    schema's words are what the tool now is, and `BUILTIN_TOOL_DESCRIPTIONS`
    carries retrieval-shaped extras the schema has no business carrying (the
    synonyms and "use this for 'what's running'" hints a person types). Deriving
    rather than replacing is `Law 1`: nothing a previous row wrote for the
    embedding is lost, and an edit to either half moves this text and the
    fingerprint below with it.
    """
    desc = BUILTIN_TOOL_DESCRIPTIONS.get(name, "")
    schema = (schema_desc if schema_desc is not None else schema_descriptions()).get(name, "")
    parts = [f"Tool: {name}"]
    if schema:
        parts.append(schema)
    if desc and desc.strip() != schema.strip():
        parts.append(desc)
    return "\n".join(parts)


def builtin_index_fingerprint(schema_desc: Optional[Dict[str, str]] = None) -> str:
    """A hash of the built-in tool index's names **and** their text.

    `B1343`. Was `sha256(",".join(sorted(BUILTIN_TOOL_DESCRIPTIONS.keys())))` —
    the keys and nothing else — so by its own value an edited description was
    the same index as the one before it. (Re-measured, `Law 3`: the field was
    also **read nowhere**, so the row's stated consequence — "the selector goes
    on retrieving against the old words" — did not happen; `index_builtin_tools`
    re-upserts freshly-encoded documents on every call. The defect was a cache
    key with no cache, and both halves are fixed here: the key covers the text,
    and it is read.)
    """
    schema_desc = schema_desc if schema_desc is not None else schema_descriptions()
    payload = "\n\n".join(
        f"{name}\x00{builtin_index_text(name, schema_desc)}"
        for name in sorted(BUILTIN_TOOL_DESCRIPTIONS)
    )
    return hashlib.sha256(payload.encode()).hexdigest()


# `B1876`. A turn that asks for a workflow — by the word, by the room's own
# name ("Automations", "the Workbench"), or by describing one by its event
# ("when a document is created, …") — is offered the tool that drafts and runs
# workflows. `manage_tasks` reached a turn only through schedule words, so
# "draft a workflow that summarises new mail" and the drafter's own example
# "When a document is created, write a three-line summary of it." were turns
# without it. One pair of patterns, asked by both the keyword selector below
# and the domain classifier (`agent_loop._classify_agent_request`), so the two
# cannot disagree about what a workflow request is (`Law 7`).
#
# The event pattern wants "when"/"whenever" AND, in the same sentence, a thing
# that happens to something — "arrives", "comes in", "is created", "is added",
# a webhook. "When I was young we lived by the sea" says neither, and is
# offered what it always was.
WORKFLOW_WORDS_RE = re.compile(
    r"\b(?:workflows?|automations?|automat(?:e|ed|es|ing)|workbench)\b", re.I)
WORKFLOW_EVENT_RE = re.compile(
    r"\bwhen(?:ever)?\b[^.?!;\n]{0,80}?\b(?:arrives?|comes? in|lands?|fires?|webhooks?"
    r"|(?:is|are) (?:created|added|updated|uploaded|saved|received|posted|opened)"
    r"|gets? (?:created|added|uploaded))\b",
    re.I)


def asks_for_a_workflow(text: str) -> bool:
    """`B1876`. True when the request names a workflow or describes one by
    its event. The one test both selectors ask."""
    body = str(text or "")
    return bool(WORKFLOW_WORDS_RE.search(body) or WORKFLOW_EVENT_RE.search(body))


# `B2905`. A turn about machines and networks, by its own words: the classifier and
# the keyword selector both ask here. An address or a range; a word that is only ever
# a network's or a server room's; or a machine spoken of as one's own ("our servers",
# "which switch"). `server` alone is not one: a model server is Forge's.
GEAR_WORDS_RE = re.compile(
    r"(?<![\w.])\d{1,3}(?:\.\d{1,3}){3}(?![\w.]*\w)|(?<![\w:])(?:[0-9a-f]{1,4}:){2,8}[0-9a-f:]{0,40}/\d{1,3}\b"
    r"|\b(?:sub-?nets?|vlans?|cidr|dhcp|bgp|ospf|vrrp|lacp|firewalls?|port[- ]forward\w*|switch ?ports?|access points?|uplinks?|routing table"
    r"|(?:default|static) routes?|mac addresses|ip address(?:es)?|name ?servers?|dns (?:records?|zones?|servers?|names?)|reverse prox(?:y|ies)"
    r"|hypervisors?|proxmox|vcenter|vsphere|esxi|hyper-v|xcp-ng|truenas|synology|opnsense|pfsense|fortigate|vyos|mikrotik|routeros|unifi|omada"
    r"|idrac|ilo|ipmi|bmc|redfish|zfs|zpools?|raid|ceph|failed disks?|hot spares?|patch panel|pdus?|server room|data ?cent(?:er|re)s?|racks?)\b", re.I)
OWN_GEAR_RE = re.compile(
    r"\b(?:my|our|the|which|what|all|both|every|each|any|these|those) (?:\w+ )?(?:servers?|hosts?|machines?|containers?|vms?|virtual machines?|nodes?|"
    r"switch(?:es)?|routers?|gateways?|ups(?:es)?|backups?|certificates?|certs?)\b",
    re.I)
#: What makes `server`, `running` and `start` Forge's words beside a network's.
MODEL_WORDS_RE = re.compile(r"\b(?:cookbook|forge|vllm|sglang|mlx|llama\S*|ollama|lm studio|models?|qwen\S*|gemma\S*|mistral\S*|minimax\S*|gpu box|presets?|"
                            r"hugging ?face|gguf|quant\w*)\b", re.I)


def asks_about_gear(text: str) -> bool:
    """`B2905`. True when the request is about machines or networks."""
    return bool(GEAR_WORDS_RE.search(str(text or "")) or OWN_GEAR_RE.search(str(text or "")))


#: Words that ask for a page to be worked, not only read: `web_search` and
#: `web_fetch` answer the rest.
BROWSER_WORDS_RE = re.compile(
    r"\b(?:browser|browse|open\s+(?:the\s+)?(?:site|page|url|link)|"
    r"click|fill(?:\s+out)?|submit|send\s+(?:the\s+)?form|"
    r"contact\s+form|web\s*form|form\s+submission|"
    r"navigate\s+to|screenshots?\s+of|go\s+to\s+\S+\.[a-z]{2,}|"
    # An account on a page, a page to move about on, a site to try out.
    r"(?:log|sign)\s*-?in\s*to\s+\S+|scroll\s+(?:up|down|to)|"
    r"(?:test|try|check)\s+(?:out\s+)?(?:my|our|the|this|that|their|your)\s+(?:\w+\s+){0,2}"
    r"(?:web\s*(?:site|page|app)|site)|"
    r"(?:test|try|check|open)\b.{0,80}\bhttps?://(?:localhost|127\.0\.0\.1)|"
    # Something done at an address: "book a table on opentable.com".
    r"(?:book|buy|order|reserve|register|subscribe|post|star|apply)\b.{0,80}\s(?:on|at|from|to|with)\s+"
    r"(?:https?://)?[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}"
    r")\b"
    # The same thing asked for in another language, by its noun.
    r"|navegador|navigateur|браузер|przeglądark|prohlížeč|tarayıcı|浏览器|瀏覽器|ブラウザ|브라우저|متصفح|דפדפן|ब्राउज़र",
    re.I)


#: A file called by its name: "notes.txt", "src/app.py", "./deploy/values.yaml".
#: Not part of a web address or an e-mail address, and not a library whose name
#: is spelled like a file ("node.js").
FILE_NAME_RE = re.compile(
    r"(?<![\w@:/.-])(?:[~.]{0,2}/)?(?:[\w.-]+/)*"
    r"(?!(?:node|next|nuxt|vue|react|three|express|d3|chart|alpine|p5|ember|discord|socket|asp)\.)"
    r"[\w-][\w.-]*\.(?:txt|md|rst|tex|log|csv|tsv|json|jsonl|ya?ml|toml|ini|cfg|conf|env|xml|html?|css|scss|"
    r"[cm]?js|jsx|tsx?|pyi?|ipynb|rb|php|java|kt|swift|go|rs|cs|cpp|cc|hpp|lua|sql|sh|bash|zsh|ps1|bat|"
    r"pdf|docx?|xlsx?|pptx?|odt|ods|rtf)(?![\w/@]|\.\w)", re.I)


def asks_for_the_browser(text: str) -> bool:
    """True when the request is for something done on a web page. The chat route
    and the agent loop ask the same question, so the built-in browser's tools
    arrive on the same words whichever of them starts the turn."""
    return bool(BROWSER_WORDS_RE.search(FILE_NAME_RE.sub(" ", str(text or ""))))



# ── Performance (the owner, 2026-12-23: "Performance is horrible") ─────────
#
# Both selectors below ran one `re.search` per word with the pattern built on
# the spot: 638 keyword hints and every tool name, on every turn. Python's
# `re` cache holds 512 patterns, so the hints alone evicted each other and
# every turn compiled all of them again, and pushed the agent loop's own
# patterns out of the cache with them. Measured on the turn path
# (`py-spy`, 2026-12-23), the two loops were ~60% of tool selection, about
# 190 ms of a turn's 680 ms preparation. The answers are the same:
#
#   * a keyword group matches when any one word in it does, so one
#     alternation of the escaped words, `\b(?:w1|w2|…)\b`, compiled once per
#     group, answers exactly what `any(re.search(\bw\b))` did (an
#     alternation backtracks to the next word when a boundary fails);
#   * a mention is the token with no `[a-z0-9_]` on either side, which a
#     `str.find` scan checks without a pattern at all.
_KEYWORD_GROUP_RES: Dict[FrozenSet[str], "re.Pattern[str]"] = {}


def _keyword_group_re(keywords) -> "re.Pattern[str]":
    key = frozenset(keywords)
    pat = _KEYWORD_GROUP_RES.get(key)
    if pat is None:
        pat = re.compile(r"\b(?:" + "|".join(re.escape(kw) for kw in sorted(key)) + r")\b")
        _KEYWORD_GROUP_RES[key] = pat
    return pat


def _is_word_char(ch: str) -> bool:
    return ("a" <= ch <= "z") or ("0" <= ch <= "9") or ch == "_"


def _mentions_word(text: str, token: str) -> bool:
    """`(?<![a-z0-9_])token(?![a-z0-9_])` in *text*, without compiling it."""
    start = text.find(token)
    n = len(token)
    while start != -1:
        before = text[start - 1] if start else ""
        after = text[start + n] if start + n < len(text) else ""
        if not (before and _is_word_char(before)) and not (after and _is_word_char(after)):
            return True
        start = text.find(token, start + 1)
    return False

class ToolIndex:
    """ChromaDB-backed tool index for RAG-based tool selection."""

    #: `B1343`. A class-level default so `index_builtin_tools` can read it on an
    #: instance built past `__init__` (`ToolIndex.__new__`, which the lane tests
    #: use), rather than the method having to guard an attribute of its own
    #: class.
    _fingerprint: str = ""

    def __init__(self):
        self._lanes = build_embedding_lanes(COLLECTION_NAME)
        if not self._lanes:
            raise RuntimeError("No embedding lanes available")
        self._embedder = self._lanes[0].client
        self._collection = next(
            (lane.collection for lane in self._lanes if lane.name == LANE_FASTEMBED),
            self._lanes[0].collection,
        )
        migrate_legacy_collection(COLLECTION_NAME, self._lanes)
        self._fingerprint = ""
        self._mcp_generation = -1
        self._healthy = True
        logger.info("ToolIndex initialized (lanes=%s)", [lane.name for lane in self._lanes])

    @property
    def healthy(self):
        return self._healthy

    def _embed(self, texts: List[str]) -> List[List[float]]:
        if not self._lanes:
            return []
        vecs = self._lanes[0].encode(texts)
        if np is not None:
            return np.array(vecs, dtype=np.float32).tolist()
        return [list(v) for v in vecs]

    def index_builtin_tools(self):
        """Index all built-in tool descriptions."""
        docs = []
        ids = []
        metadatas = []
        # `B1343`. One text per tool, derived from the schema the model reads,
        # and one fingerprint over the names AND that text.
        _schema_desc = schema_descriptions()
        _fp = builtin_index_fingerprint(_schema_desc)
        if _fp and _fp == self._fingerprint:
            # The field used to be written and read nowhere. Read: a second call
            # in one process re-encodes 81 descriptions for an index that has
            # not moved. A changed description changes the hash, so this can
            # never serve stale words — which is the half of `B1343` the old
            # key-only hash could not promise.
            logger.debug("Built-in tool index unchanged (fingerprint %s)", _fp[:12])
            return
        for name in BUILTIN_TOOL_DESCRIPTIONS:
            doc_text = builtin_index_text(name, _schema_desc)
            docs.append(doc_text)
            ids.append(f"builtin_{name}")
            metadatas.append({"tool_name": name, "tool_type": "builtin"})

        if not docs:
            return

        # Drop any stale builtin_* entries that aren't in the current
        # registry. Without this, upsert leaves them in place and RAG keeps
        # surfacing tools that no longer exist.
        #
        # This comment used to name *"the old vault_* set"* as the example, and
        # `B1390` / `D-2026-10-14-01` §4 put those three back: they are in
        # `BUILTIN_TOOL_DESCRIPTIONS` above, so they are in `ids` and this
        # prune keeps them. The sentence is corrected rather than left to read
        # as a claim this tree no longer supports.
        indexed = False
        for lane in self._lanes:
            try:
                existing = lane.collection.get(where={"tool_type": "builtin"})
                existing_ids = (existing or {}).get("ids") or []
                stale = [i for i in existing_ids if i not in set(ids)]
                if stale:
                    lane.collection.delete(ids=stale)
                    logger.info(f"Pruned {len(stale)} stale builtin tool entries from {lane.name} index")
            except Exception as e:
                logger.debug(f"Stale-pruning skipped for {lane.name}: {e}")

            try:
                lane.collection.upsert(
                    ids=ids,
                    documents=docs,
                    embeddings=lane.encode(docs),
                    metadatas=metadatas,
                )
                indexed = True
            except Exception as e:
                logger.warning("Builtin tool indexing failed in %s lane: %s", lane.name, e)
        if not indexed:
            self._healthy = False
            raise RuntimeError("Builtin tool indexing failed in all embedding lanes")
        self._fingerprint = _fp
        logger.info(f"Indexed {len(docs)} built-in tools (fingerprint {_fp[:12]})")

    def index_mcp_tools(self, mcp_mgr, disabled_map: Optional[Dict] = None):
        """Index MCP tool descriptions. Call after MCP servers connect/disconnect."""
        if not mcp_mgr:
            return

        # Get current MCP generation to avoid redundant reindexing
        gen = getattr(mcp_mgr, '_generation', 0)
        if gen == self._mcp_generation:
            return

        # Remove old MCP entries
        for lane in self._lanes:
            try:
                existing = lane.collection.get(where={"tool_type": "mcp"})
                if existing and existing["ids"]:
                    lane.collection.delete(ids=existing["ids"])
            except Exception as exc:
                # `P3-17`: this clears the previous MCP rows before reindexing.
                # Swallowed, the new rows are added beside the old ones and the
                # index serves tools that no longer exist.
                logger.warning("Failed to clear stale MCP rows before reindexing: %s", exc)

        # Get current MCP tools
        try:
            all_tools = mcp_mgr.get_tool_descriptions_for_prompt(disabled_map or {})
        except Exception:
            all_tools = ""

        if not all_tools:
            self._mcp_generation = gen
            return

        # Parse MCP tool descriptions from the prompt text
        docs = []
        ids = []
        metadatas = []
        current_server = ""
        for line in all_tools.strip().split("\n"):
            line = line.strip()
            # Track which server section we're in (for context in descriptions)
            if line.startswith("**") and line.endswith(":**"):
                current_server = line.strip("*: ")
            elif line.startswith("- ") and ":" in line:
                # Format: "- tool_name: description"
                name_desc = line[2:].split(":", 1)
                if len(name_desc) == 2:
                    name = name_desc[0].strip()
                    desc = name_desc[1].strip()
                    # Include server identity in the indexed text so RAG can
                    # distinguish "list_emails for server-a" from "list_emails for server-b"
                    server_ctx = f" (server: {current_server})" if current_server else ""
                    doc_text = f"Tool: {name}{server_ctx}\n{desc}"
                    docs.append(doc_text)
                    ids.append(f"mcp_{name}")
                    metadatas.append({"tool_name": name, "tool_type": "mcp"})

        if not docs:
            self._mcp_generation = gen
            return

        indexed = False
        for lane in self._lanes:
            try:
                lane.collection.upsert(
                    ids=ids,
                    documents=docs,
                    embeddings=lane.encode(docs),
                    metadatas=metadatas,
                )
                indexed = True
            except Exception as e:
                logger.warning("MCP tool indexing failed in %s lane: %s", lane.name, e)
        if not indexed:
            logger.warning("MCP tool indexing failed in all embedding lanes")
            return
        self._mcp_generation = gen
        logger.info(f"Indexed {len(docs)} MCP tools")

    def retrieve(self, query: str, k: int = 8) -> List[str]:
        """Retrieve the top-K most relevant tool names for a query."""
        rows = []
        lane_priority = {LANE_CUSTOM: 0, LANE_FASTEMBED: 1}
        for lane in self._lanes:
            try:
                count = lane.count()
                if count == 0:
                    continue
                results = lane.collection.query(
                    query_embeddings=lane.encode([query]),
                    n_results=min(k, count),
                    include=["metadatas", "distances"],
                )
                if not results or not results.get("metadatas"):
                    continue
                distances = results.get("distances") or []
                for list_idx, meta_list in enumerate(results["metadatas"]):
                    distance_list = distances[list_idx] if list_idx < len(distances) else []
                    for idx, meta in enumerate(meta_list):
                        name = meta.get("tool_name", "")
                        if name:
                            distance = distance_list[idx] if idx < len(distance_list) else 1.0
                            rows.append({
                                "tool_name": name,
                                "score": round(1.0 - distance, 4),
                                "embedding_lane": lane.name,
                            })
            except Exception as e:
                logger.warning("Tool retrieval failed in %s lane: %s", lane.name, e)
        rows.sort(key=lambda row: (-row["score"], lane_priority.get(row["embedding_lane"], 99)))
        return [row["tool_name"] for row in dedupe_results(rows, id_key="tool_name", limit=k)]

    # Structural recurring-schedule intent. Catches the cadence adverbs and bare
    # clock times ("at 7:30 am", "7am"); "every <word>" is `_every_is_a_cadence`
    # below. Used in addition to the literal keyword hints.
    _SCHEDULE_RE = re.compile(
        r"\b(?:daily|nightly|hourly|weekly|monthly)\b"
        r"|\beach\s+(?:day|morning|night|week|hour|evening)\b"
        r"|\bat\s+\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)\b",  # at 7:30 am / at 7am
        re.I,
    )

    # `B502`. This regex's first branch was `\bevery\s+\w+`, typo-resilient on
    # purpose ("every dya") and so also a schedule in *"check every file"*,
    # *"every time i push"* and *"every one of them"* — `every` as a quantifier.
    # `GAP-ANALYSIS.md` measured `manage_tasks` offered in 17 of 39 runs and
    # called 0. The row declined to pick a list of non-temporal words out of
    # somebody's traffic, and this does not: it names what a **cadence** is —
    # a unit of time or a day — which is a property of English, not of a
    # corpus, and keeps the typo tolerance by allowing one edit to one of those
    # words (only a swap of adjacent letters for a word of three letters or
    # fewer, so "dya" is "day" and "man" is not "mon").
    _CADENCE_WORDS = frozenset({
        "second", "seconds", "sec", "secs", "minute", "minutes", "min", "mins",
        "hour", "hours", "hr", "hrs", "day", "days", "night", "nights",
        "morning", "mornings", "afternoon", "afternoons", "evening", "evenings",
        "weekday", "weekdays", "weekend", "weekends", "week", "weeks",
        "fortnight", "month", "months", "quarter", "quarters", "year", "years",
        "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
        "mon", "tue", "tues", "wed", "thu", "thur", "thurs", "fri", "sat", "sun",
    })
    _EVERY_RE = re.compile(
        r"\bevery\s+(?:(?:\d+|other|few|couple(?:\s+of)?|two|three|four|five|six|"
        r"seven|eight|nine|ten|twelve|fifteen|twenty|thirty)\s+)?([a-z]+)",
        re.I,
    )

    # `B503`. The session hint set below was contiguous phrases, so a count or a
    # determiner between the verb and the noun broke it: *"rename the last
    # twelve chats"* matched none of eighteen, and the generic `rename` in the
    # document set offered the wrong family entirely. A phrase list cannot say
    # "these words, in this order, with anything between", so this does: the
    # verb, up to five words, then the noun. It replaces the thirteen phrases
    # it covers; the ones it does not ("my chats", "chat history", …) stay.
    _SESSION_NOUN_RE = re.compile(
        r"\b(?:(?:re)?name|archive|delete|fork|retitle)\b(?:\W+\w+){0,5}?\W+"
        r"(?:chats?|sessions?|conversations?)\b",
        re.I,
    )
    _SESSION_TOOLS = frozenset({"list_sessions", "manage_session"})

    @staticmethod
    def _one_edit_from(word: str, target: str) -> bool:
        """One insertion, deletion, substitution or adjacent swap apart — only
        the swap for a word of three letters or fewer (`B502`)."""
        if word == target:
            return True
        short = len(word) <= 3
        if len(word) == len(target):
            diff = [i for i in range(len(word)) if word[i] != target[i]]
            if (len(diff) == 2 and diff[1] == diff[0] + 1
                    and word[diff[0]] == target[diff[1]] and word[diff[1]] == target[diff[0]]):
                return True
            return not short and len(diff) == 1
        if short or abs(len(word) - len(target)) != 1:
            return False
        longer, shorter = (word, target) if len(word) > len(target) else (target, word)
        return any(longer[:i] + longer[i + 1:] == shorter for i in range(len(longer)))

    @staticmethod
    def every_is_a_cadence(text: str) -> bool:
        """`every <cadence>`, typo-tolerant; `every <thing>` is not one (`B502`)."""
        for m in ToolIndex._EVERY_RE.finditer(text or ""):
            word = m.group(1).lower()
            if any(ToolIndex._one_edit_from(word, c) for c in ToolIndex._CADENCE_WORDS):
                return True
        return False
    _WEB_RE = re.compile(
        r"https?://|www\.|\b(?:visit|open|fetch|check|read)\s+(?:this\s+)?(?:url|link|site|website|page)\b",
        re.I,
    )

    # Keyword hints: if the query mentions these words, force-include the tools.
    _KEYWORD_HINTS = {
        # NOTE: "tell" was removed from this set. It fired on any "tell me ..."
        # request (e.g. "visit <url> and tell me the title"), force-including the
        # whole email toolset and crowding out the relevant tools — the model then
        # believed it had only email tools and refused web/other tasks (#1707).
        frozenset({"email", "emails", "mail", "mails", "gmail", "googlemail", "message", "messages", "send", "reply", "replies", "inbox", "unread"}):
            # `P17-06`. This set calls itself "the whole email toolset" and was
            # missing five of the eighteen — the four draft/search tools and
            # `download_attachment` — which are the ones with no function
            # schema, so the keyword path was their only route into a *selected*
            # tool set. Leaving them out meant that on the no-embeddings path
            # the agent could `send_email` and could not `draft_email`, while
            # `send_email`'s own description told it to prefer the draft.
            {"list_email_accounts", "list_emails", "read_email", "search_emails",
             "scan_email_unsubscribes", "unsubscribe_email", "send_email",
             "draft_email", "draft_email_reply", "ai_draft_email_reply",
             "reply_to_email", "bulk_email", "delete_email", "archive_email",
             "mark_email_read", "download_attachment", "resolve_contact",
             "ui_control"},
        # Several of them: the loop's own test for file work reads the singular.
        frozenset({"files", "folders", "directories", "repos"}):
            {"ls", "read_file", "glob", "grep"},
        frozenset({"calendar", "event", "meeting", "schedule", "appointment"}):
            {"manage_calendar"},
        # `B1390` / `D-2026-10-14-01` §4. The vault's three tools are callable
        # now, so the no-embeddings path needs a route to them for the same
        # reason the email set above needed one: without a keyword hint the
        # only way in is a retrieval index this install may not have built.
        # `vault_search` is listed first in intent — it is the one that cannot
        # leak a secret, and it returns the `item_id` the other two need.
        frozenset({"vault", "password", "passwords", "passphrase", "credential",
                   "credentials", "secret", "secrets", "api key", "api keys",
                   "bitwarden", "login details"}):
            {"vault_search", "vault_get", "vault_unlock"},
        # Detached background `bash` jobs (#!bg): check on / read output / kill.
        frozenset({"background job", "background jobs", "bg job", "bg jobs",
                   "background task", "is the job done", "check the job",
                   "check on that job", "job output", "kill the job",
                   "kill the background", "stop the background", "running job"}):
            {"manage_bg_jobs"},
        frozenset({"note", "todo", "reminder", "remind", "checklist", "remember to"}):
            {"manage_notes"},
        # `P24-30`. A row of money.
        frozenset({"ledger", "bookkeeping", "invoice", "invoices", "bill", "bills", "expense",
                   "expenses", "payroll", "cash flow", "cashflow", "budget", "owed", "owing",
                   "receivable", "payable", "revenue this month", "spend this month"}):
            {"ledger_table"},
        # `B1373`. The person's own procedures. `manage_skills` reached a turn
        # only when the catalogue shipped (`B1360`) — no hint named it, no domain
        # seeded it — so on a window the product cannot prove, where the suite
        # planner keeps only what is pinned (`reason=window_unknown`), *"use the
        # rotate-logs skill"* was offered ten tools and not the one it named.
        # Phrases where the bare word would over-reach: "procedure" alone is in
        # medical and legal text; "procedure for" asks for one.
        frozenset({"skill", "skills", "is there a skill", "procedure for",
                   "runbook", "how do we usually", "add this to my skills",
                   "save this as a skill"}):
            {"manage_skills", "use_skill"},
        # Chat/session management. "rename" alone maps to documents below, so a
        # request like "rename the last 12 sessions/chats" needs these session
        # keywords to surface the right tools (NOT app_api — /api/sessions is
        # owner-filtered and returns empty for tool calls).
        #
        # `B503`. "rename chat", "archive the session", "name my chats" and the
        # ten others like them are `_SESSION_NOUN_RE` now — a verb, anything up
        # to five words, a noun — so "rename the last twelve chats" is one too.
        frozenset({"sessions", "my chats", "these chats", "those chats",
                   "chat history", "rename them"}):
            {"list_sessions", "manage_session"},
        frozenset({"recurring", "every day", "every hour", "every morning",
                   "every evening", "every night", "every week", "each morning",
                   "daily task", "background task", "scheduled task", "schedule a",
                   "automatically", "auto-summarize", "auto summarize",
                   "cron", "periodically", "on a schedule", "set up a task",
                   "create a task", "summarize my inbox every", "remind me every"}):
            {"manage_tasks"},
        frozenset({"contact", "address", "phone", "who is"}):
            {"resolve_contact", "manage_contact"},
        frozenset({"save contact", "add contact", "new contact", "update contact",
                   "edit contact", "delete contact", "remove contact",
                   "save this person", "add to contacts", "save to contacts",
                   # "add <name> to (my) contacts" — words between 'add' and
                   # 'contacts' break the literal phrase match above, so anchor
                   # on the tail.
                   "to my contacts", "to contacts", "to address book",
                   # "save this for <person>" / "save it for <person>" — the user
                   # is storing info on a known person without using the literal
                   # word 'contact'. Catches the address/phone-paste pattern.
                   "save this for", "save it for", "save for",
                   "save this one for", "save that for",
                   # Postal-address-like signals
                   "postal code", "zip code", "street address",
                   "mailing address", "their address"}):
            {"manage_contact"},
        # "Ask another model" intent → chat_with_model relays to a
        # different model and returns its answer. ask_teacher escalates
        # to the configured teacher. (second_opinion was removed.)
        frozenset({"ask gpt", "ask claude", "ask gemini", "ask deepseek",
                   "ask minimax", "ask qwen", "ask the", "ask another model",
                   "what does", "what would", "second opinion", "other model",
                   "different model", "compare answers", "compare models",
                   "delegate to", "have model"}):
            {"chat_with_model", "ask_teacher", "list_models"},
        # Deep research intent (incl. common typo "reserach")
        frozenset({"web search", "search the web", "search online", "look up",
                   "find info online", "find information online",
                   "find info", "find information", "online about",
                   "on the internet", "google", "latest", "current", "news",
                   "weather", "forecast", "stock price", "price of"}):
            {"web_search", "web_fetch"},
        frozenset({"research", "reserach", "reasearch", "look into", "investigate",
                   "deep dive", "deep research", "find out about", "study up on",
                   "report on", "do research", "look up everything"}):
            {"trigger_research"},
        # Settings-change intent — "change my…/set my…/use X for…/turn on…".
        frozenset({"change my", "set my", "use the voice", "change the voice",
                   "my voice", "tts voice", "search engine", "default model",
                   "teacher model", "task model", "background model", "image quality",
                   "reminder channel", "send reminders to", "remind me by",
                   "speak faster", "speak slower", "agent timeout", "token budget",
                   "max tool calls", "use this model for", "use that model for",
                   "my settings", "change setting", "change a setting", "set setting",
                   "preference", "preferences", "configure"}):
            {"manage_settings", "ui_control"},
        # API-integration intent → the api_call tool. Mirrors the agent-loop
        # "integrations" domain so api_call still surfaces on the retrieval and
        # keyword-fallback paths (not just the deterministic domain seed) when a
        # user names a connected service.
        frozenset({"api_call", "api call", "integration", "integrations",
                   "home assistant", "homeassistant", "miniflux", "gitea",
                   "linkding", "jellyfin"}):
            {"api_call"},
        # Managing EXISTING research in the Library — open/read/find/delete.
        frozenset({"my research", "the research", "research on", "open research",
                   "read research", "find research", "delete research",
                   "remove research", "list research", "my reports", "the report",
                   "saved research", "research library", "past research",
                   "research i did", "research about"}):
            {"manage_research", "trigger_research"},
        # Document edit/update intent
        frozenset({"edit", "change", "fix", "rewrite", "update",
                   "replace", "add a", "tweak", "modify", "rename", "paragraph",
                   "section", "line", "the doc", "the docs", "the document", "the documents", "in the doc", "in the docs", "in document"}):
            {"edit_document", "update_document", "create_document", "suggest_document"},
        # Document deletion / management — include generic open/find/read/show
        # verbs + file/doc synonyms so "open my <X>", "find the <X>", "delete
        # <X>" reach manage_documents even without the literal word "document".
        frozenset({"delete this doc", "delete the doc", "delete document",
                   "remove document", "remove the doc", "trash", "list document", "list documents",
                   "list doc", "list docs", "all my docs", "my document", "my documents", "my doc", "my docs", "my files",
                   "open the", "open my", "open document", "open doc", "find the",
                   "find my", "find document", "read the", "read my", "show me the",
                   "show my", "the file", "my file", "the report", "the write-up",
                   "the writeup", "saved document", "in my library", "in the library"}):
            {"manage_documents", "edit_document"},
        # `P21-02`. Folders — "sort my documents into folders", "file these
        # under Clients". Phrases, not a bare "folder": an email or a workspace
        # request says "folder" as often as a document one does.
        frozenset({"into folders", "into a folder", "document folder", "documents folder",
                   "my folders", "organise my documents", "organize my documents",
                   "organise my docs", "organize my docs", "organise my files",
                   "organize my files", "sort my documents", "sort my docs",
                   "tidy my documents", "file my documents", "file these",
                   "move my documents", "move my docs"}):
            {"manage_documents"},
        # `P20-04`. Computer use on the workstation. Phrases, not bare "click",
        # "screen" or "ubuntu", which a document or a shell request says just as
        # often; the tool is hidden anyway unless the workstation would answer.
        frozenset({"workstation", "the desktop", "on the desktop", "computer use",
                   "use the computer", "on the screen", "take a screenshot", "gui",
                   # `B2760`: what the person calls it.
                   "the vm", "your vm", "my vm", "virtual machine", "reboot", "power cycle",
                   "power on", "power off", "turn on the vm"}):
            {"computer"},
        # `P25-05`. The agent browser.
        frozenset({"browser", "website", "web page", "log in to", "fill in the form",
                   "click on", "open the site", "on the site",
                   # `P25-10`: the person pointing at the page they mean.
                   "this page", "pointed at", "pointing at", "page i'm on", "in the browser"}):
            {"agent_browser"},
        # `P27-07`. A command signed in with a vault login.
        frozenset({"my login", "with my login", "signed in", "credentials", "vault",
                   "api key", "sign in to", "authenticate"}):
            {"shell_with_login", "agent_browser", "connections"},
        # `P16-20` / `D-2026-10-25-03`. What network the workstation is on,
        # and whether it can reach a host.
        frozenset({"my network", "the network", "subnet", "subnets", "lan", "vlan",
                   "can you reach", "is it reachable", "reachable", "connectivity",
                   "can't connect", "cannot connect", "my interfaces", "ip address"}):
            {"network"},
        # `B2595`. How the person's servers and network are doing.
        frozenset({"prometheus", "grafana", "promql", "metrics", "telemetry", "monitoring",
                   "alerts firing", "alert firing", "my servers", "my server", "server health",
                   "cpu usage", "memory usage", "disk usage", "disk space", "is it up",
                   "is it down", "scrape", "exporter", "node_exporter", "uptime",
                   # `B2620`: the device kinds beyond hosts.
                   "my ups", "the ups", "on battery", "idrac", "ipmi", "bmc", "redfish", "proxmox",
                   "snmp", "smart status", "blackbox", "cert expiry",
                   # `B2629`: the backends that are not a Prometheus.
                   "influxdb", "influx", "influxql", "flux query", "graphite", "zabbix",
                   # `B2630`: the hosted ones and the search clusters.
                   "datadog", "new relic", "newrelic", "nrql", "metricbeat", "elasticsearch",
                   "opensearch", "es|ql"}):
            {"telemetry"},
        # `B2722`. The person's own machines and services, by name.
        frozenset({"infrastructure", "homelab", "home lab", "my rack", "network map", "my services",
                   "network topology", "network buildout", "network inventory",
                   "is it up", "still up", "is up", "is running", "add it to the map",
                   "runs on port", "on port", "self-hosted", "selfhosted", "my machines",
                   # `B2727`: the changes.
                   "firewall", "firewall rule", "open a port", "open port", "port forward", "deploy", "spin up",
                   "set up a server", "provision", "roll out"}):
            {"infra"},
        # `B2660`. Asking a host itself why.
        frozenset({"my host", "the host", "on the server", "journal", "journalctl", "systemctl",
                   "service status", "failed services", "why is it down", "diagnose", "logs on",
                   "container logs", "disk full", "smart", "zpool", "dmesg", "proxmox node"}):
            {"host"},
        # `B2572`. Groups, notifications, shares, templates and signatures.
        frozenset({"group", "groups", "my group", "team members", "add to the group",
                   "who's in", "notification", "notifications", "share with", "shared with me",
                   "share it with", "unshare", "template", "templates", "fill the template",
                   "signature", "signatures"}):
            {"collab"},
        # `B2465`. Pantheon Boards.
        frozenset({"board", "boards", "kanban", "the board", "card", "cards", "backlog", "sprint",
                   "ticket", "tickets", "in progress", "move the card", "file a card", "triage",
                   "inbox card", "wip", "sprints", "epic", "epics", "user story", "user stories",
                   "agile", "scrum", "waterfall", "story points", "velocity"}):
            {"board"},
        # `code-ide` P20. The Code page: projects, review, problems, tests.
        frozenset({"code page", "ide", "the ide", "open the project", "open project", "my projects",
                   "which projects", "pending changes", "waiting for review", "run the tests",
                   "run tests", "test results", "failing tests", "problems panel", "new project",
                   "build an app", "build a site", "coding"}):
            {"code"},
        # `code-ide` P6. The project's language servers.
        frozenset({"definition", "go to definition", "references", "find usages", "who calls",
                   "call hierarchy", "type error", "type errors", "diagnostics", "lsp",
                   "language server", "symbols", "where is it defined", "implementation of"}):
            {"lsp"},
        # `code-ide` P9. A child session for part of the work.
        frozenset({"subagent", "sub-agent", "subtask", "sub-task", "in parallel", "in the background",
                   "explore agent", "general agent", "child session", "delegate", "hand off",
                   "split the work", "at the same time"}):
            {"subtask"},
        # `code-ide` P7. The program under its debugger.
        frozenset({"debugger", "breakpoint", "breakpoints", "step through", "step into",
                   "stack trace", "call stack", "inspect variables", "debug it", "debug this",
                   "debugpy", "gdb", "lldb", "delve", "why does it crash", "segfault"}):
            {"debug"},
        # `P25-03`. The person's own git.
        frozenset({"git", "commit my", "pull request", "repository", "repo", "git clone",
                   "github", "gitlab"}):
            {"git"},
        # Theme / UI control intent
        frozenset({"theme", "color scheme", "colors of the ui", "make it dark",
                   "make it light", "make the ui", "switch theme", "change theme",
                   "dark mode", "light mode", "toggle"}):
            {"ui_control"},
        # Forge / model serving intent — user says "kill cookbook",
        # "stop the model", "what's running", etc.
        frozenset({"cookbook", "kill cookbook", "stop cookbook",
                   "stop the model", "kill the model", "kill my model",
                   "what's running", "what is running", "whats running",
                   "running models", "running model", "running server",
                   "shut down vllm", "shutdown vllm", "stop vllm",
                   "stop serving", "kill serve", "cancel serve"}):
            {"list_served_models", "stop_served_model"},
        # Forge serve / launch / preset / server selection
        frozenset({"serve", "launch", "spin up", "start the model", "run the model",
                   "debug launch", "launch command", "drivers", "driver",
                   "preset", "presets", "which server", "what servers",
                   "gpu box", "cookbook server", "vllm", "sglang", "mlx", "llama.cpp",
                   "on the server", "on the gpu"}):
            {"serve_preset", "serve_model", "list_serve_presets",
             "list_cookbook_servers", "list_cached_models"},
        # Forge downloads
        frozenset({"download", "downloading", "downloads",
                   "cancel download", "stop download", "kill download",
                   "what's downloading", "download progress", "pull model", "grab model"}):
            {"list_downloads", "cancel_download", "download_model",
             "list_cookbook_servers"},
        # HuggingFace search + cached model browse
        frozenset({"huggingface", "hugging face", "hf search",
                   "find a model", "search models", "search for a model",
                   "models for", "best model for"}):
            {"search_hf_models", "list_cached_models"},
        frozenset({"cached models", "list models", "my models",
                   "what models do i have", "is it downloaded",
                   "do i have", "already downloaded", "on disk"}):
            {"list_cached_models", "search_hf_models"},
        # Tool on/off / panel open intent — user says "turn off shell",
        # "disable search", "open library", "show gallery", etc.
        frozenset({"turn off", "turn on", "disable", "enable",
                   "shell off", "shell on", "search off", "search on",
                   "research off", "research on", "incognito",
                   "switch model", "change model", "set mode", "agent mode", "chat mode",
                   "open library", "open documents", "open gallery", "open email",
                   "open inbox", "open settings", "open memories", "open memory",
                   "open skills", "open notes", "open chats", "open sessions",
                   "show library", "show gallery", "show inbox", "show settings",
                   "show memory", "show memories", "show skills", "show notes",
                   "show chats", "show sessions", "show documents"}):
            {"ui_control"},
        # Document creation intent
        frozenset({"write a", "create a doc", "draft", "compose", "poem", "story",
                   "essay", "outline", "letter"}):
            {"create_document", "edit_document", "update_document"},
    }

    def get_tools_for_query(
        self, query: str, k: int = 8, always_include: Optional[Set[str]] = None
    ) -> Set[str]:
        """Get the set of tool names to include for a given user query."""
        # `B1350` (fx11-cap). `is not None`, not `or`: an **empty**
        # `always_include` is a caller saying "this turn's privileges allow
        # none of the floor", and `or` read that as "no preference" and handed
        # back the uncapped `ALWAYS_AVAILABLE`. `select_without_embeddings`
        # below already asks it this way; two siblings, one of them widening
        # on a falsy value (`Law 7`).
        base = set(ALWAYS_AVAILABLE if always_include is None else always_include)
        retrieved = self.retrieve(query, k=k)
        base.update(retrieved)
        return self.select_without_embeddings(query, base)

    @staticmethod
    def select_without_embeddings(
        query: str, base: Optional[Set[str]] = None
    ) -> Set[str]:
        """The deterministic half of tool selection: keywords, structure, steering.

        `P17-14`. **This used to be written twice and the two copies had
        drifted.** The body below lived inline in `get_tools_for_query`, and
        `src/agent_loop.py` carried a second, shorter copy for the case where
        the embedding backend is unavailable or slow — the path a person
        actually meets, since it is the one that runs when ChromaDB is down.
        That copy matched with `kw in ql` rather than on word boundaries, and
        it ran none of the structural signals at all. Measured on this tree
        before the change:

          * `"this document is unreadable"` selected **16** tools there against
            **3** here — the whole email family, because `"unread"` is a
            substring of `"unreadable"`. That is issue #1707 exactly, whose fix
            is recorded in `_KEYWORD_HINTS` and was applied to one of the two
            call sites (`Law 13`).
          * `"visit https://example.com and tell me the title"` selected **3**
            tools there against **5** here, because `_WEB_RE` never ran — so
            the fallback path could not fetch a URL the user had pasted.

        Over-selection and under-selection in the same function, in opposite
        directions, which is what makes this a `Law 14` row rather than a tuning
        one: the fix is not to correct the copy, it is to stop there being one.
        `get_tools_for_query` is now this function plus retrieval, and the
        agent-loop fallback is this function with no retrieval.

        Takes and returns a plain set so it can be scored without a collection,
        an embedding lane or a ChromaDB service — `.pantheon/retrieval_eval.py`
        `--kind tools` calls exactly this.
        """
        base = set(base if base is not None else ALWAYS_AVAILABLE)
        # Keyword-based force-include for common intents. Match on word
        # boundaries, not raw substrings, so short hints like "fix", "line",
        # "serve", "reply" or "unread" don't fire inside unrelated words
        # ("prefix", "deadline"/"online", "observe"/"reserve", "replying",
        # "unreadable"). Same word-boundary matching used in topic_analyzer.
        # The words inside a file's name are not the request's: "calendar.md"
        # is a file, not the calendar.
        ql = FILE_NAME_RE.sub(" ", query).lower()
        for keywords, tools in ToolIndex._KEYWORD_HINTS.items():
            if _keyword_group_re(keywords).search(ql):
                base.update(tools)
        # Structural scheduling-intent detection — typo-resilient (the literal
        # keyword "every day" misses "every dya"). Catches "every <cadence>",
        # daily/nightly/etc., or a clock time like "at 7:30 am" / "7am", which
        # all signal a recurring/scheduled task. Force-include manage_tasks so
        # the agent can actually create the cron job instead of fumbling.
        # `B502`: "every file" / "every time" are not cadences.
        if ToolIndex._SCHEDULE_RE.search(ql) or ToolIndex.every_is_a_cadence(ql):
            base.add("manage_tasks")
        # `B1876`: "workflow", "automation", "the Workbench", or an event
        # phrased as a sentence ("when a document is created, …").
        if asks_for_a_workflow(ql):
            base.add("manage_tasks")
            # `B1878`: and the one that reads, tests and explains the
            # workflows that exist — offered on such a turn only.
            base.add("manage_workflows")
        # `B2905`: machines and networks, by their own words.
        if asks_about_gear(ql):
            base.update({"infra", "host"})
        # `B503`: a session verb and a session noun with words between them.
        if ToolIndex._SESSION_NOUN_RE.search(ql):
            base.update(ToolIndex._SESSION_TOOLS)
        # URL/site requests need web tools even when embedding retrieval is
        # stubbed/unavailable. Keep this structural, not always-on, so trivial
        # prompts do not drag web schemas into the agent context.
        if ToolIndex._WEB_RE.search(query):
            base.update({"web_search", "web_fetch"})
        # Hard steering: when the query is a clear "save info about a specific
        # person" pattern (address paste + name, phone next to a name, etc.),
        # the model has been observed defaulting to manage_memory even with
        # manage_contact in the toolset. Pull memory out for these queries so
        # the model literally cannot pick it. ALWAYS_AVAILABLE includes
        # manage_memory by default; we override that here.
        # The "for/to <word>" check needs to allow lowercase names (users
        # don't always capitalize) but filter out timing/pronoun stopwords
        # so "save this for later" / "save for tomorrow" don't trigger.
        _CONTACT_STOPWORDS_AFTER_FOR = {
            "later", "tomorrow", "yesterday", "now", "then", "today",
            "tonight", "me", "us", "you", "him", "her", "them", "myself",
            "yourself", "next", "this", "that", "the", "a", "an", "future",
            "real", "use", "uses", "another", "future", "reference",
        }
        # Regex catches "save (this|it|the|her|...|<noun>) for <name>" / "to my
        # contacts" patterns. More forgiving than literal-keyword matching —
        # 'save this address for Alex' uses one extra word between 'save' and
        # 'for' that breaks the contiguous 'save this for' phrase.
        save_for_match = re.search(
            r"\bsave\b(?:\s+\w+){0,3}\s+(?:for|to)\s+([A-Za-z]+)",
            ql,
        )
        # "to my contacts", "into my contacts", "in my address book", etc.
        to_contacts = re.search(r"\b(?:to|in|into)\s+(?:my\s+)?(?:contacts|address\s+book)\b", ql)
        # Possessive: "save (his|her|their) (address|phone|email|number) ..."
        # — strong contact signal even without "for <name>". Force-include
        # manage_contact here too since the keyword fallback misses this
        # construction.
        possessive_contact = re.search(
            r"\bsave\b(?:\s+\w+){0,2}\s+(?:his|her|their)\s+(?:address|phone|number|email|contact|details)",
            ql,
        )
        word_after = (
            save_for_match.group(1).lower() if save_for_match else None
        )
        contact_only_signal = (
            (save_for_match is not None
             and word_after is not None
             and word_after not in _CONTACT_STOPWORDS_AFTER_FOR)
            or to_contacts is not None
            or possessive_contact is not None
        )
        if possessive_contact is not None:
            base.add("manage_contact")
        if contact_only_signal and "manage_contact" in base:
            base.discard("manage_memory")
        return base


# ── `B1368` (fx9-suite). The whole suite by default, narrowed deterministically
#
# **What the tree did before this.** `ALWAYS_AVAILABLE` above is three tools.
# Everything else — the sixteen email tools, calendar, notes, tasks, documents,
# files, shell, web, research, skills **and every registered MCP tool** —
# reached a turn only by winning a **top-8 vector retrieval** inside a 1.5s
# timeout (`src/agent_loop.py`, `_TOOL_SELECTION_TIMEOUT_SECONDS`), with the
# keyword selector above as the fallback when the embedding backend was slow,
# down or absent. So about eleven of seventy-four were offered and *which*
# eleven depended on whether an embedding lookup answered in time. Measured on
# `0bd089d` across twenty runs of one question: the `tools` array varied with
# embeddings up/down and MCP up/down. That variation was the owner's
# "intermittent".
#
# **What it does now.** A turn offers every tool the person's privileges allow
# — built-ins, every registered MCP tool, the skill-invoking tools — whenever
# the set fits the model's proven window with working room left
# (`src/context_budget.tool_suite_room`). When it does not fit, `plan_tool_suite`
# narrows by a **declared order** and nothing else: no vector score, no race, no
# embedding availability in the answer. Same input, same tools, every time.
#
# **Why the vector index does not decide this any more.** Measured with
# `.pantheon/retrieval_eval.py --kind tools` on `0bd089d` (29 fixture probes, 81
# tools in the surface): the deterministic selector scores **recall 0.97 /
# refusal 0.93** against the embedding path's **0.83 / 0.83**, offering 5.8
# tools per query against 7.8. The vector lane is not a better judge of which
# tools a request needs — it is a judge that sometimes does not answer, which is
# strictly worse. It stays reachable (`ToolIndex.retrieve`,
# `get_tools_for_query`, app warmup, the eval harness) and off for the
# chat/agent turn's offer — and, since `B1372`, for a scheduled task's — behind one
# declared switch (`agent_loop._TOOL_RETRIEVAL_SELECTS_THE_TURN`) rather than
# deleted blind (`Law 1`).

#: The order the lowest tier is filled in when a window cannot hold everything.
#: Declared, not scored: the domains a person asks about most, then the ones a
#: turn reaches for after it has already started working. A name in no domain
#: sorts after every domain, alphabetically, so the order is total.
SUITE_DOMAIN_ORDER: Tuple[str, ...] = (
    "web",
    "files",
    "documents",
    "email",
    "notes_calendar_tasks",
    "contacts",
    "sessions",
    "integrations",
    "ui",
    "settings",
    "cookbook",
)

#: Why a turn's set is not the whole suite. `Law 10`: the turn records one of
#: these rather than leaving a short list to be read as "that is all there is".
SUITE_REASON_WHOLE = "whole_suite"
SUITE_REASON_WINDOW = "window"
SUITE_REASON_WINDOW_UNKNOWN = "window_unknown"
#: `B1755`. The window had room, but the model is served locally and the
#: operator's `local_tool_budget_tokens` ceiling narrowed the set.
SUITE_REASON_LOCAL = "local_budget"

#: `B1755`. Offered on every partial turn, because it is how the model reaches
#: the part of the suite this turn did not carry.
FIND_TOOLS = "find_tools"

#: `B1878`. Tools a turn carries only when it asks for them — its words pin
#: one (a keyword hint, a domain the classifier matched, a name), or the
#: conversation was offered it last turn (`keep`). Otherwise the plan leaves it
#: out of the turn altogether: not offered to fill a window's spare room, not
#: in the whole suite, not counted in the notice or the receipt — so a turn
#: that does not ask is offered exactly what it was before the tool existed.
#: It stays loadable: `ToolSuite.on_request` names it, and `find_tools` loads
#: it when the model looks for it. The owner's rule (2026-11-07): the slim set
#: a first message carries does not grow by a tool its words did not ask for.
ON_REQUEST_ONLY: FrozenSet[str] = frozenset({"manage_workflows"})


@dataclass(frozen=True)
class ToolSuite:
    """What this turn offers, what it held back, and why.

    `candidates` is every name the person's privileges allow this turn — the
    denominator. `offered` is the set the request and the prompt are both built
    from, so the two cannot disagree (`Law 13`). `withheld` is sorted, so a
    receipt of it is stable.
    """

    candidates: FrozenSet[str] = field(default_factory=frozenset)
    offered: FrozenSet[str] = field(default_factory=frozenset)
    withheld: Tuple[str, ...] = ()
    partial: bool = False
    reason: str = SUITE_REASON_WHOLE
    room: int = 0
    cost: int = 0
    window: int = 0
    window_known: bool = True
    # `B1369`. **Where `window` came from.** One of `model_context.CONTEXT_BASES`
    # — `reported` (an endpoint said so), `known_table` (a substring of the
    # model's *name* matched `KNOWN_CONTEXT_WINDOWS`) or `fallback`. `window_known`
    # was True for the first two indistinguishably, so a narrowed turn could not
    # be read back to say whether the room it narrowed against was measured or
    # guessed from a name. Carried as data: the vocabulary belongs to the module
    # that decides it, and `test_the_window_says_where_it_came_from` asserts this
    # field only ever holds one of those three rather than this file keeping a
    # second copy of the list (`Law 7`).
    window_basis: str = ""
    pinned: Tuple[str, ...] = ()
    over_room: bool = False
    #: `B1878`. The `ON_REQUEST_ONLY` names this turn did not ask for and so
    #: left out of `candidates`; `find_tools` may still load them.
    on_request: Tuple[str, ...] = ()

    def as_record(self) -> Dict[str, object]:
        """The shape the run receipt stores (`src/events.record_run_config`)."""
        return {
            "offered": len(self.offered),
            "candidates": len(self.candidates),
            "withheld": list(self.withheld),
            "reason": self.reason,
            "room_tokens": int(self.room),
            "cost_tokens": int(self.cost),
            "window": int(self.window),
            "window_known": bool(self.window_known),
            "basis": str(self.window_basis or ""),
            "over_room": bool(self.over_room),
        }


def names_the_request_pins(
    text: str,
    candidates: Iterable[str],
    *,
    mcp_tools: Optional[Dict[str, Iterable[str]]] = None,
) -> Set[str]:
    """Tools the person's own words named, which are never withheld.

    `B1368` rule 4. A request that says *"use web search"*, *"call
    mcp__weather__lookup_raid"* or *"ask my weather server"* has named what it
    wants, and a budget is not a reason to answer *"I do not have that tool"*.
    Matched on word boundaries, in the request's own text, against:

    * a candidate's name as written (`web_search`);
    * the same name with its underscores as spaces (*"web search"*), because a
      person types the words and not the identifier;
    * a fully-qualified MCP name (`mcp__{server_id}__{tool_name}` —
      `FORBIDDEN.md` Part 1, matched, never rewritten);
    * an MCP **server**'s name or id, which pins every tool that server serves.

    `mcp_tools` maps a server's name *and* its id to the qualified names it
    serves. Pure text and a dict: no store, no index, no network.
    """
    body = str(text or "")
    if not body.strip():
        return set()
    low = body.lower()
    pinned: Set[str] = set()

    def mentions(token: str) -> bool:
        token = str(token or "").strip().lower()
        if len(token) < 2:
            return False
        return _mentions_word(low, token)

    for name in candidates or ():
        name = str(name or "")
        if not name:
            continue
        if mentions(name):
            pinned.add(name)
            continue
        spaced = name.replace("_", " ")
        if spaced != name and len(spaced) >= 5 and spaced.lower() in low:
            pinned.add(name)
    for server, tools in (mcp_tools or {}).items():
        if mentions(server):
            pinned.update(str(t) for t in (tools or ()) if t)
    return pinned


def suite_priority_order(
    candidates: Iterable[str],
    *,
    pinned: Iterable[str] = (),
    mcp: Iterable[str] = (),
    keyword_picks: Iterable[str] = (),
    domains: Iterable[str] = (),
    domain_map: Optional[Dict[str, Set[str]]] = None,
    domain_order: Sequence[str] = SUITE_DOMAIN_ORDER,
) -> List[str]:
    """Every candidate, once, in the order a short window fills them.

    The tiers, and why each one is a decision somebody made rather than a score:

    1. **pinned** — `ALWAYS_AVAILABLE`, the loop's irreducible primitives, and
       every tool the request itself named (an exact tool name, a domain whose
       words the turn's own deterministic intent classifier matched, or an MCP
       server the person mentioned). These are never withheld, whatever else
       happens, so they are first and the caller takes them unconditionally.
    2. **MCP** — a person who registered a server registered it to be reached.
       It is not a candidate that must win a lottery.
    3. **the request's own words** — `select_without_embeddings`, the keyword and
       structural selector above. Pure text, always answers, and measured better
       than the embedding path on the product's own probe corpus.
    4. **the turn's intent domains**, in the order the classifier reported them
       (sorted, so two runs of one turn agree).
    5. **everything else**, by `domain_order` then by name.

    Returns a list, not a set: the order *is* the answer.
    """
    pool = set(candidates or ())
    out: List[str] = []
    seen: Set[str] = set()

    def take(names: Iterable[str]) -> None:
        for name in sorted(n for n in names if n in pool and n not in seen):
            seen.add(name)
            out.append(name)

    take(pinned)
    take(mcp)
    take(keyword_picks)
    dmap = domain_map or {}
    for domain in sorted(str(d) for d in (domains or ())):
        take(dmap.get(domain) or ())
    for domain in domain_order:
        take(dmap.get(domain) or ())
    take(pool)
    return out


def plan_tool_suite(
    candidates: Iterable[str],
    *,
    cost: Callable[[str], int],
    room: int,
    window: int = 0,
    window_known: bool = True,
    window_basis: str = "",
    pinned: Iterable[str] = (),
    mcp: Iterable[str] = (),
    keyword_picks: Iterable[str] = (),
    domains: Iterable[str] = (),
    domain_map: Optional[Dict[str, Set[str]]] = None,
    domain_order: Sequence[str] = SUITE_DOMAIN_ORDER,
    keep: Iterable[str] = (),
    local_cap: int = 0,
    fill: bool = False,
) -> ToolSuite:
    """Decide this turn's tool set: the whole suite, or a deterministic part.

    `B2121`. A part is what the turn asked for — the pinned names, the
    request's keyword picks, its intent domains' tools, the connected MCP tools
    (the owner's own servers, 2026-10-14) and `keep`. The walk used to go on
    through the built-in "everything else" until the room was spent, so a local
    model's 8,000-token room was always spent: measured on the owner's desktop (2026-11-15), "a
    name for a cat" shipped 22 tool schemas nobody asked for and a 12,008-token
    first request. The rest is one `find_tools` call away, by name, by words
    or by area, so nothing is out of reach; it is only not pre-paid. `fill=True`
    restores the old walk for a caller that wants the room used.

    `B1755`. `keep` is the set this conversation was offered last turn. When it
    still fits, this turn's set is `keep` plus whatever the request pins and
    nothing else, so the tool block (and the system prompt built from it) stays
    byte-identical between turns and a local server's prompt cache survives;
    it only grows when the person names something new. `local_cap` is the
    ceiling `tool_suite_room` applied for a local model, recorded as the reason
    when it is what narrowed the set. `find_tools` is offered on every partial
    turn, because it is how the model reaches the rest.

    `cost(name)` is the tokens that name's definition spends in the window —
    `src/context_budget.tool_schema_tokens` on its schema, 0 for a name that has
    no schema (a fenced-only tool costs the prompt, which the prompt's own
    assembly accounts for). `room` is `tool_suite_room(...)["room"]`.

    The whole suite wins whenever it fits: no narrowing, no notice, nothing to
    explain. When it does not fit, the walk is `suite_priority_order` and a name
    whose cost would cross `room` is skipped and the walk continues — skipping
    rather than stopping offers strictly more tools and is just as
    deterministic. `pinned` is taken before the budget is consulted at all,
    because a tool the request named is never withheld; when the pinned set
    alone crosses `room`, `over_room` says so instead of a pinned tool being
    dropped (`Law 10`).
    """
    pool = {str(n) for n in (candidates or ()) if n}
    # `B1878`. A tool offered only on request is out of this turn unless the
    # turn asked for it: its words pinned it, a domain it matched seeds it, or
    # the conversation carried it last turn.
    asked = ({str(n) for n in (pinned or ())} | {str(n) for n in (keyword_picks or ())}
             | {str(n) for n in (keep or ())})
    for domain in domains or ():
        asked |= {str(n) for n in ((domain_map or {}).get(str(domain)) or ())}
    held = (pool & ON_REQUEST_ONLY) - asked
    pool -= held
    pinned_in = {str(n) for n in (pinned or ()) if str(n) in pool}
    whole_cost = sum(int(cost(name) or 0) for name in pool)
    room = max(0, int(room or 0))
    if whole_cost <= room:
        return ToolSuite(
            candidates=frozenset(pool), offered=frozenset(pool), withheld=(),
            partial=False, reason=SUITE_REASON_WHOLE, room=room, cost=whole_cost,
            window=int(window or 0), window_known=bool(window_known),
            window_basis=str(window_basis or ""),
            pinned=tuple(sorted(pinned_in)),
            on_request=tuple(sorted(held)),
        )

    if FIND_TOOLS in pool:
        pinned_in.add(FIND_TOOLS)
    kept = {str(n) for n in (keep or ()) if str(n) in pool} | pinned_in
    kept_cost = sum(int(cost(name) or 0) for name in kept)
    offered: Set[str] = set()
    spent = 0
    # A kept set carries what last turn added after its plan (a domain's
    # tools, a matched skill's toolsets: `agent_browser` alone is ~2,500
    # tokens), so it can sit over `room`. When nothing new is pinned it is
    # honoured up to half the room again; past that, or when the room really
    # shrank, the set is planned afresh, which costs one cache miss.
    _nothing_new = pinned_in <= (set(str(n) for n in keep or ()) | {FIND_TOOLS})
    _keep_ceiling = room + room // 2 if _nothing_new else room
    if keep and kept_cost <= _keep_ceiling:
        offered = set(kept)
        spent = kept_cost
    else:
        order = suite_priority_order(
            pool, pinned=pinned_in, mcp=mcp, keyword_picks=keyword_picks,
            domains=domains, domain_map=domain_map, domain_order=domain_order,
        )
        if not fill:
            # Owner-registered MCP servers stay in: connecting one is the
            # person saying they want it on hand (the owner, 2026-10-14:
            # *"even with its own MCP's provided"*).
            asked_for = (set(pinned_in) | {str(n) for n in (keyword_picks or ())}
                         | {str(n) for n in (mcp or ())})
            for domain in domains or ():
                asked_for |= {str(n) for n in ((domain_map or {}).get(str(domain)) or ())}
            order = [name for name in order if name in asked_for]
        for name in order:
            price = int(cost(name) or 0)
            if name in pinned_in:
                offered.add(name)
                spent += price
                continue
            if spent + price > room:
                continue
            offered.add(name)
            spent += price
    if local_cap:
        reason = SUITE_REASON_LOCAL
    else:
        reason = SUITE_REASON_WINDOW if window_known else SUITE_REASON_WINDOW_UNKNOWN
    return ToolSuite(
        candidates=frozenset(pool), offered=frozenset(offered),
        withheld=tuple(sorted(pool - offered)),
        partial=bool(pool - offered),
        reason=reason,
        room=room, cost=spent, window=int(window or 0),
        window_known=bool(window_known), window_basis=str(window_basis or ""),
        pinned=tuple(sorted(pinned_in)),
        over_room=spent > room,
        on_request=tuple(sorted(held)),
    )


# ── Singleton ──

_tool_index: Optional[ToolIndex] = None
_last_attempt = 0.0
_RETRY_INTERVAL = 30.0


def get_tool_index() -> Optional[ToolIndex]:
    """Get or create the singleton ToolIndex. Returns None if unavailable."""
    global _tool_index, _last_attempt

    if _tool_index is not None and _tool_index.healthy:
        return _tool_index

    now = time.monotonic()
    if now - _last_attempt < _RETRY_INTERVAL:
        return None
    _last_attempt = now

    try:
        _tool_index = ToolIndex()
        _tool_index.index_builtin_tools()
        return _tool_index
    except Exception as e:
        logger.warning(f"ToolIndex init failed (will retry in {_RETRY_INTERVAL}s): {e}")
        _tool_index = None
        return None


def reset_tool_index() -> None:
    """Clear the singleton so embedding endpoint changes rebuild tool lanes."""
    global _tool_index, _last_attempt
    _tool_index = None
    _last_attempt = 0.0
