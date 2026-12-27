# SPDX-License-Identifier: AGPL-3.0-or-later
"""
agent_tools.py — Facade module.

Re-exports tool parsing, schemas, execution, and implementations
for backward compatibility. All importers continue to work unchanged.

Sub-modules:
  - tool_parsing.py: regex patterns, parse/strip functions
  - tool_schemas.py: FUNCTION_TOOL_SCHEMAS, function_call_to_tool_block
  - tool_execution.py: execute_tool_block, format_tool_result, MCP helpers
  - tool_implementations.py: all do_* tool functions
"""

import logging
from collections import namedtuple

from src.tool_security import BUILTIN_EMAIL_TOOLS
from src.tool_utils import _truncate, get_mcp_manager, set_mcp_manager

logger = logging.getLogger(__name__)

from .host_tools import HostShellTool
from .computer_tools import ComputerTool
from .git_tools import GitTool
from .lsp_tools import LspTool
from .code_tools import CodeTool
from .debug_tools import DebugTool
from src.code_children import SubtaskTool
from .browser_tools import BrowserTool
from .login_shell_tools import LoginShellTool
from .connections_tools import ConnectionsTool
from .network_tools import NetworkTool
from .telemetry_tools import TelemetryTool
from .hosts_tools import HostTool
from .infra_tools import InfraTool
from .subprocess_tools import BashTool, PythonTool
from .web_tools import WebSearchTool, WebFetchTool
from .filesystem_tools import ReadFileTool, WriteFileTool, EditFileTool, ApplyPatchTool, LsTool, GlobTool, GrepTool, GetWorkspaceTool
from .coding_tools import TodoWriteTool
from .document_tools import CreateDocumentTool, UpdateDocumentTool, EditDocumentTool, SuggestDocumentTool, ManageDocumentTool
from .interaction_tools import AskUserTool, UpdatePlanTool
from .model_interaction_tools import ChatWithModelTool, AskTeacherTool, ListModelsTool
from .bg_job_tools import ManageBgJobsTool
from src.apollo.tool import ApolloTool
from src.apollo.fleet_tool import FleetTool
from src.boards.tool import BoardTool
from .session_tools import CreateSessionTool, ListSessionsTool, SendToSessionTool, ManageSessionTool, ReadChatTool
from .admin_tools import (
    ADMIN_TOOL_HANDLERS,
    do_manage_endpoints, do_manage_mcp, do_manage_webhooks,
    do_manage_tokens, do_manage_settings,
)

TOOL_HANDLERS = {
    "bash": BashTool().execute,
    "host_shell": HostShellTool().execute,
    "python": PythonTool().execute,
    "web_search": WebSearchTool().execute,
    "web_fetch": WebFetchTool().execute,
    "read_file": ReadFileTool().execute,
    "write_file": WriteFileTool().execute,
    "edit_file": EditFileTool().execute,
    "apply_patch": ApplyPatchTool().execute,
    "todowrite": TodoWriteTool().execute,
    "ls": LsTool().execute,
    "glob": GlobTool().execute,
    "grep": GrepTool().execute,
    "create_document": CreateDocumentTool().execute,
    "update_document": UpdateDocumentTool().execute,
    "edit_document": EditDocumentTool().execute,
    "suggest_document": SuggestDocumentTool().execute,
    "manage_documents": ManageDocumentTool().execute,
    "get_workspace": GetWorkspaceTool().execute,
    "ask_user": AskUserTool().execute,
    "update_plan": UpdatePlanTool().execute,
    "chat_with_model": ChatWithModelTool().execute,
    "ask_teacher": AskTeacherTool().execute,
    "list_models": ListModelsTool().execute,
    "manage_bg_jobs": ManageBgJobsTool().execute,
    "create_session": CreateSessionTool().execute,
    "list_sessions": ListSessionsTool().execute,
    "send_to_session": SendToSessionTool().execute,
    "manage_session": ManageSessionTool().execute,
    # `B1621`. One of the person's own chats, read through, a page at a time.
    "read_chat": ReadChatTool().execute,
    # Apollo's tasks, notebook and what it knows (`src/apollo/tool.py`).
    "apollo": ApolloTool().execute,
    "fleet": FleetTool().execute,
    # `B2465`. Pantheon Boards. Dispatched by name in `tool_execution` with the
    # owner, the session and the agent: who acts on a card is the whole question.
    "board": BoardTool().execute,
    # `P20-04`. The workstation's screen, mouse and keyboard. Dispatched by name
    # in `tool_execution` (it needs the owner, which the registry fallback does
    # not pass), offered only when the workstation would answer this person.
    "computer": ComputerTool().execute,
    # `P25-03`. The person's own git. Dispatched by name in `tool_execution`
    # (it needs the owner and the turn's workspace).
    "git": GitTool().execute,
    # `code-ide` P6 (`B2325`). The project's language servers. Dispatched by
    # name in `tool_execution`, as `git` is (it needs the owner and workspace).
    "lsp": LspTool().execute,
    # `code-ide` P20 (`B2434`). The Code page from a chat: projects, opening one
    # (the person's Code page follows), review, problems and tests. Dispatched
    # by name in `tool_execution`, as `lsp` is.
    "code": CodeTool().execute,
    # `code-ide` P7 (`B2327`). The program under its debugger, the session the
    # Code window shows. Dispatched by name in `tool_execution`, as `lsp` is.
    "debug": DebugTool().execute,
    # `code-ide` P9 (`B2329`). A child session on the fleet engine, for the
    # chat's own work. Dispatched by name in `tool_execution`, as `debug` is.
    "subtask": SubtaskTool().execute,
    # `P25-05`. The person's own browser in their workstation. Dispatched by
    # name in `tool_execution`, as `computer` is (it needs the owner).
    "agent_browser": BrowserTool().execute,
    # `P27-07`. One command with logins from the person's vault in its
    # environment. Dispatched by name in `tool_execution`, as `git` is.
    "shell_with_login": LoginShellTool().execute,
    # `P27-09`. What this agent may sign in to. Dispatched by name, as `git` is.
    "connections": ConnectionsTool().execute,
    # `P16-20`. Looking at the network the workstation sits on. Dispatched by
    # name, as `agent_browser` is (it needs the owner).
    "network": NetworkTool().execute,
    # `B2595`. The linked Prometheus or Grafana, read. Dispatched by name, as
    # `network` is (it needs the owner).
    "telemetry": TelemetryTool().execute,
    # `B2660`. A person's own hosts, diagnosed. Dispatched by name, as
    # `telemetry` is (it needs the owner).
    "host": HostTool().execute,
    # `B2722`. The person's own map of their infrastructure. Dispatched by
    # name too: whose map, and which chat's words, are the whole question.
    "infra": InfraTool().execute,
}
# Config/integration admin tools (manage_endpoints/mcp/webhooks/tokens/settings).
TOOL_HANDLERS.update(ADMIN_TOOL_HANDLERS)

# ---------------------------------------------------------------------------
# Constants (re-exported for backward compatibility — single source of truth
# is src.constants; always prefer importing from there for new code)
# ---------------------------------------------------------------------------
MAX_AGENT_ROUNDS = 50
SHELL_TIMEOUT = 60
PYTHON_TIMEOUT = 30

# Tool types that trigger execution
TOOL_TAGS = {"bash", "python", "web_search", "web_fetch", "read_file", "write_file", "edit_file",
             "apply_patch", "todowrite",
             "grep", "glob", "ls", "get_workspace", "manage_bg_jobs",
             "create_document", "update_document", "edit_document",
             "search_chats", "read_chat", "apollo", "fleet", "board", "collab",
             "chat_with_model", "create_session", "list_sessions",
             "send_to_session",
             "pipeline",
             "manage_session", "manage_memory", "list_models",
             "ui_control", "generate_image", "ask_user", "update_plan",
             "manage_tasks", "api_call", "ask_teacher", "manage_skills",
             # `B1878`. Read, test and explain workflows; offered on request only.
             "manage_workflows",
             # `B1737`. The model opens or searches skills itself, read-only.
             "use_skill",
             # `B1755`. Loads tools a partial turn did not carry.
             "find_tools",
             "suggest_document",
             "manage_endpoints", "manage_mcp", "manage_webhooks",
             "manage_tokens", "manage_documents", "manage_settings",
             "manage_notes", "manage_calendar",
             # `P24-30`. The finance agents' table.
             "ledger_table",
             # `B66`, and the third time this exact omission has shipped — see
             # the `tail_serve_output` note below. The system prompt names
             # `manage_rag` twice and tells the agent to offload large tool
             # results into it, but the name was in no tag set: `parse_tool_blocks`
             # gates on this set, so the block returned [] with no ToolBlock, so
             # not even the "Unknown tool" path ran. No error, no event row, and
             # `strip_tool_blocks` left the raw fence visible in the reply while
             # the agent said it had stored the data.
             # `B1390` / `D-2026-10-14-01` §4. These three were in four
             # registers — `tool_security`, `tool_capabilities`, `tool_policy`
             # and `agent_stops` — and in no tag set, so `dispatch_name_for`
             # returned `None`, `selectable_tool_names` withheld them and a
             # call for one was answered with *"The model returned an empty
             # response."* `fx11-reach` proposed retiring the names; the owner
             # ruled they should be callable instead. The admin gate, the
             # blocked-tool set and the credential stop are untouched.
             "vault_search", "vault_get", "vault_unlock",
             "manage_rag",
             # `P17-11`. A command on the HOST, through the agent the operator
             # started there. Governed by the same "enable shell" toggle as
             # `bash` — one switch for "may the agent run commands", because a
             # second one is a second thing to forget to turn off (`Law 14`).
             "host_shell",
             "resolve_contact", "manage_contact",
             # `P20-04`. Computer use on the workstation (`D-2026-09-30-03`).
             "computer",
             # `P25-03`. The person's own git, as them, where their shell runs.
             "git",
             # `code-ide` P6. The project's language servers, asked.
             "lsp",
             # `code-ide` P20. The Code page: projects, review, problems, tests.
             "code",
             # `code-ide` P7. The program run under its debugger, as the person.
             "debug",
             # `code-ide` P9. A child session (general or explore) for a part of the work.
             "subtask",
             # `P25-05`. The agent browser: Firefox in the person's workstation.
             "agent_browser",
             # `P27-07`. A command with vault logins in its environment.
             "shell_with_login",
             # `P27-09`. The logins an agent may use, and a test of one.
             "connections",
             # `P16-20`. Looking at the network the workstation sits on.
             "network",
             # `B2595`. Reading the linked Prometheus or Grafana.
             "telemetry",
             # `B2660`. Diagnosing the person's own hosts.
             "host",
             # `B2722`. The person's own map of their infrastructure.
             "infra",
             # Email tool names come from BUILTIN_EMAIL_TOOLS (unioned below)
             # so the fence regex, dispatch, and non-admin blocklist all cover
             # the same set.
             # Forge tools (LLM serving + downloads). Without these
             # entries, native function calls to e.g. list_served_models
             # are rejected as "Unknown function call" before reaching
             # the dispatcher — silent failure for the whole cookbook
             # surface.
             "download_model", "serve_model",
             "list_served_models", "stop_served_model",
             "list_downloads", "cancel_download",
             "search_hf_models", "list_cached_models",
             "list_serve_presets", "serve_preset", "adopt_served_model",
             "list_cookbook_servers",
             # Added 2026-08-30, and the comment eight lines above already
             # described this exact failure for the rest of this family — one
             # member was missed. `tail_serve_output` was in
             # `FUNCTION_TOOL_SCHEMAS`, in the system prompt, in the RAG tool
             # index and in the `cookbook` toolset group, and not here, so both
             # call channels rejected it: `function_call_to_tool_block` and
             # `parse_tool_blocks` each gate on this set. `do_serve_model`
             # *orders* the model to call it after every serve — "Do not tell
             # the user to check logs; you have the log tool" — so the agent
             # reached for the crash traceback at the one moment it matters and
             # the call was silently dropped.
             "tail_serve_output",
             # Other tools the agent reaches for that were also missing.
             "edit_image", "trigger_research", "manage_research",
             # Generic loopback to any UI-button endpoint (cookbook,
             # gallery, email folders, etc.) — agent uses this when
             # there's no named tool wrapper for the action.
             "app_api"} | BUILTIN_EMAIL_TOOLS

ToolBlock = namedtuple("ToolBlock", ["tool_type", "content"])

# ---------------------------------------------------------------------------
# Re-exports from sub-modules
# ---------------------------------------------------------------------------

# Parsing and schemas — re-exported LAZILY (`B1118`). Both modules import
# `ToolBlock` and `TOOL_TAGS` back out of this facade at their top, so the
# eager `from src.tool_parsing import …` / `from src.tool_schemas import …`
# that stood here made a cycle that resolved only when this facade was
# imported first. Entered through either module instead, the re-export asked a
# half-built module for a name it had not reached yet — measured on `7a7f9b2`:
# `import src.tool_schemas` and `import src.tool_parsing` each raised
# `ImportError` in a fresh interpreter. It had cost an outage (`B131`, two MCP
# servers that would not start) and a tool count that moved with import order
# (`B830`, 83 cold / 85 warm). Resolved on first use, through the shape
# `src/tool_implementations.py` already uses for its own facade cycle
# (`Law 14`): the object handed out is the module's own (`Law 7`), and it is
# cached here, so a second read is an ordinary attribute.
_LAZY_REEXPORTS = {
    "parse_tool_blocks": "src.tool_parsing",
    "strip_tool_blocks": "src.tool_parsing",
    "_TOOL_NAME_MAP": "src.tool_parsing",
    "_TOOL_BLOCK_RE": "src.tool_parsing",
    "_TOOL_CALL_RE": "src.tool_parsing",
    "_XML_TOOL_CALL_RE": "src.tool_parsing",
    "_XML_INVOKE_RE": "src.tool_parsing",
    "_XML_PARAM_RE": "src.tool_parsing",
    "FUNCTION_TOOL_SCHEMAS": "src.tool_schemas",
    "function_call_to_tool_block": "src.tool_schemas",
}


def __getattr__(name):
    module = _LAZY_REEXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib
    value = getattr(importlib.import_module(module), name)
    globals()[name] = value
    return value

# Execution
from src.tool_execution import (  # noqa: E402, F401
    execute_tool_block,
    format_tool_result,
)

# Document functions
from .document_tools import (
    set_active_document, 
    set_active_model
)

# Implementations
from src.tool_implementations import (  # noqa: E402, F401
    do_search_chats,
    do_manage_skills,
    do_manage_tasks,
    do_api_call,
)
