# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2617`. A bundled skill written for another harness names this product's tools.

The 286 vendored skills (`library/ecc/`) were written for Claude Code. When the
model opened one, `use_skill` put one line above it: *"where it names a tool you
were not offered, use the closest tool you have"*. Counted on 2026-12-20, 28 of
them name a tool by the other harness's name — `MultiEdit`, `Task(...)`,
`TodoWrite`, `AskUserQuestion`, `mcp__memory__*`, or a `tools: Read, Write,
Edit, Bash, Grep, Glob` line. Working out that `Task` is `subtask` and
`MultiEdit` is `edit_file` is a fair ask of a frontier model and a coin toss
for the small local models Pantheon is built to run.

Now the line under the note names this product's tool for each foreign name
the skill actually uses, and only those — and a capitalised word in ordinary
prose ("Read the file") or C#'s `` `Task` `` type is not taken for a tool.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_the_frontmatter_tool_list_is_mapped():
    from src.tools.system import library_tool_names

    line = library_tool_names("---\nname: x\ntools: Read, Write, Edit, Bash, Grep, Glob\n---\nDo it.")
    for pair in ("Read → `read_file`", "Write → `write_file`", "Edit → `edit_file`",
                 "Bash → `bash`", "Grep → `grep`", "Glob → `glob`"):
        assert pair in line


def test_distinct_names_and_foreign_servers_are_mapped_where_they_stand():
    from src.tools.system import library_tool_names

    line = library_tool_names("Use MultiEdit, then TodoWrite, then AskUserQuestion. "
                              "Store it with mcp__memory__create_entities.")
    assert "MultiEdit → `edit_file`" in line
    assert "TodoWrite → `todowrite`" in line
    assert "AskUserQuestion → `ask_user`" in line
    assert "mcp__memory__* → `manage_memory`" in line


def test_prose_and_a_csharp_type_are_not_taken_for_tools():
    from src.tools.system import library_tool_names

    assert library_tool_names("Read the error. Edit the smallest thing. "
                              "Return `Task` from async methods.") == ""
    assert "Task → `subtask`" in library_tool_names("Launch three with the Task tool.")
    assert "Task → `subtask`" in library_tool_names("Call `Task(subagent_type=...)`.")


def test_every_name_it_maps_to_is_a_tool_this_product_has():
    from src import tool_schemas as ts
    from src.tools import system

    native = {s.get("name") or s["function"]["name"] for s in ts.FUNCTION_TOOL_SCHEMAS}
    targets = {ours for _, ours in system._FOREIGN_TOOL_NAMES}
    targets |= {ours for _, ours in system._FOREIGN_MCP_PREFIXES}
    assert targets <= native, targets - native


def test_the_shipped_library_count_is_the_one_the_row_names():
    from src.tools.system import library_tool_names

    lib = ROOT / "library" / "ecc" / "skills"
    named = [d.name for d in lib.iterdir()
             if (d / "SKILL.md").is_file()
             and library_tool_names((d / "SKILL.md").read_text(encoding="utf-8"))]
    assert len(named) == 28, sorted(named)
    assert "dotnet-patterns" not in named, "C#'s `Task` type is not the tool"


def test_opening_a_vendored_skill_carries_the_line(monkeypatch, tmp_path):
    import src.constants
    from src.tools import system

    monkeypatch.setattr(src.constants, "DATA_DIR", str(tmp_path))
    out = asyncio.run(system.do_use_skill(json.dumps({"name": "autonomous-loops"})))
    text = out["results"]
    assert text.startswith(system.USE_SKILL_LIBRARY_NOTE)
    assert "Task → `subtask`" in text.split("\n\n", 1)[0]
