# SPDX-License-Identifier: AGPL-3.0-or-later
r"""`B3020`–`B3022` — three doors, one form, one word for each idea.

Pantheon has about twenty ways to start a job and said nowhere which to use.
Measured on `dev` at 78fc8c87b: Apollo, Tasks and Boards stood ninth, seventh
and tenth on the rail; one scheduler had three forms in three windows (a task,
a summoned agent, a workflow) and Apollo's check-ins in a fourth place;
*Autopilot* was both a board's switch and a host's window of playbooks; and a
procedure was a runbook, a playbook or a sheet. The owner, 2026-12-26:
*"refinement"*, then *"Three doors"*.

Nothing is taken away, so half of this file holds what was there: every rail
tile, every sidebar row by its id, and the task form for a task that exists.
The form is driven in the shared sandbox (`test_one_task_form_in_two_places_js`)
with its own markup; the pages are looked at in
`test_the_three_doors_in_a_browser.py`.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_one_task_form_in_two_places_js import _case, sandbox  # noqa: E402,F401

needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
pytestmark = needs_node

INDEX = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
JS = ROOT / "static" / "js"

#: Every tile the rail had on `dev` before this row.
TILES = {"agents", "assistant", "boards", "calendar", "code", "compare", "cookbook", "research", "email", "gallery",
         "archive", "memory", "network", "notes", "tasks", "theme", "workbench", "settings", "search-btn", "new-session",
         "delete-session", "chats", "documents"}


def _node(body: str):
    script = ("globalThis.window = globalThis; globalThis.document = { documentElement: {}, addEventListener() {},"
              " getElementById: () => null, querySelectorAll: () => [], querySelector: () => null };\n" + body)
    got = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert got.returncode == 0, got.stderr
    return json.loads(got.stdout)


# ── the doors come first, and nothing went ──────────────────────────────────

def test_the_rail_starts_with_the_three_doors_and_keeps_every_tile():
    rail = INDEX[INDEX.index('id="icon-rail"'):INDEX.index('<nav class="sidebar"')]
    ids = re.findall(r'id="rail-([\w-]+)"', rail)
    assert set(ids) - {"resize-handle"} == TILES
    launchers = [i for i in ids if i in TILES and i not in
                 {"search-btn", "new-session", "delete-session", "chats", "documents"}]
    assert launchers[:3] == ["assistant", "tasks", "boards"]
    for tile, word in (("assistant", "Ask"), ("tasks", "Schedule"), ("boards", "Track")):
        assert re.search(rf'id="rail-{tile}"[^\n]*<span class="rail-door-word" aria-hidden="true">{word}</span></button>', rail)


def test_the_drawer_starts_with_the_doors_by_the_ids_they_always_had():
    side = INDEX[INDEX.index('<nav class="sidebar"'):INDEX.index('id="sidebar-user-bar"')]
    order = [side.index(f'id="{i}"') for i in
             ("sidebar-search-btn", "tool-assistant-btn", "tool-tasks-btn", "tool-boards-btn", "sessions-section", "tools-section")]
    assert order == sorted(order)
    for row in ("tool-assistant-btn", "tool-tasks-btn", "tool-boards-btn", "tool-agents-btn", "tool-workbench-btn"):
        assert side.count(f'id="{row}"') == 1


def test_the_cockpits_rail_puts_the_doors_in_their_own_band_after_search():
    src = (JS / "cockpit.js").read_text(encoding="utf-8")
    bands = src[src.index("const RAIL_BANDS = ["):src.index("];", src.index("const RAIL_BANDS = ["))]
    lines = [re.findall(r"\['((?:ck-)?rail-[\w-]+)'", ln) for ln in bands.splitlines()]
    lines = [ln for ln in lines if ln]
    assert lines[1] == ["rail-assistant", "rail-tasks", "rail-boards"]
    named = [i for ln in lines for i in ln]
    assert len(named) == len(set(named))
    assert {f"rail-{t}" for t in TILES} - set(named) == {"rail-theme", "rail-settings", "rail-delete-session"}


def test_a_door_opens_only_onto_tools_this_person_has():
    out = _node("""
const D = await import('./static/js/doors.js');
const names = (door, off) => D.waysOf(door, (k) => !off.includes(k)).map((w) => w.label);
console.log(JSON.stringify({ words: Object.values(D.DOORS).map((d) => [d.word, d.page]),
  ask: names('ask', []), noNet: names('ask', ['network', 'research']), schedule: names('schedule', []),
  noBench: names('schedule', ['workbench']) }));
process.exit(0);
""")
    assert out["words"] == [["Ask", "Apollo"], ["Schedule", "Tasks"], ["Track", "Boards"]]
    assert out["ask"] == ["Agents", "Skills", "Deep Research", "Network", "Host playbooks"]
    assert out["noNet"] == ["Agents", "Skills", "Host playbooks"]
    assert out["schedule"] == ["Agents", "Workbench"]
    assert out["noBench"] == ["Agents"]


# ── one form for what the scheduler runs ────────────────────────────────────

_KINDS = r"""
const seen = [];
const kind = (val, label) => ({ val, label, icon: '', mount: (h) => {
  seen.push('mount ' + val);
  h.appendChild(new Node('p'));
  return { destroy: () => seen.push('gone ' + val) };
} });
const moreKinds = [kind('agent', 'Agent'), kind('workflow', 'Workflow')];
const press = (host, val) => click(q(host, 'task-form-type-toggle').querySelectorAll('.task-toggle-btn').find((b) => b.dataset.val === val));
const vals = (host) => q(host, 'task-form-type-toggle').querySelectorAll('.task-toggle-btn').map((b) => b.dataset.val);
const lit = (host) => q(host, 'task-form-type-toggle').querySelectorAll('.task-toggle-btn').filter((b) => b.classList.contains('active')).map((b) => b.dataset.val);
"""


def test_a_new_task_offers_every_kind_the_scheduler_runs_in_one_row(sandbox):  # noqa: F811
    out = _case(sandbox, {}, _KINDS + r"""
const host = hostIn();
const form = mountTaskFields(host, { moreKinds });
await tick();
q(host, 'task-form-prompt').value = 'Say what changed';
press(host, 'agent');
const on = { lit: lit(host), more: host.querySelector('.task-form').dataset.more, drawn: !!host.querySelector('.task-form-more') };
press(host, 'llm');
const back = { lit: lit(host), more: host.querySelector('.task-form').dataset.more || null,
  drawn: !!host.querySelector('.task-form-more'), prompt: q(host, 'task-form-prompt').value };
press(host, 'workflow');
const all = vals(host);
form.destroy();
console.log(JSON.stringify({ vals: all, on, back, seen, wrote: writes().length }));
""")
    assert out["vals"] == ["llm", "research", "action", "agent", "workflow"]
    assert out["on"] == {"lit": ["agent"], "more": "agent", "drawn": True}
    # Back to the prompt: what was typed is still there.
    assert out["back"] == {"lit": ["llm"], "more": None, "drawn": False, "prompt": "Say what changed"}
    assert out["seen"] == ["mount agent", "gone agent", "mount workflow", "gone workflow"]
    assert out["wrote"] == 0


def test_a_task_that_exists_keeps_the_form_it_had(sandbox):  # noqa: F811
    out = _case(sandbox, {}, _KINDS + r"""
const host = hostIn();
mountTaskFields(host, { task: { id: 't1', name: 'Backup', task_type: 'llm', trigger_type: 'schedule', prompt: 'x' }, moreKinds });
const step = hostIn();
mountTaskFields(step, { mode: 'node', task: { name: 'A', task_type: 'llm' }, moreKinds });
await tick();
console.log(JSON.stringify({ vals: vals(host), step: vals(step), save: !!q(host, 'task-form-save') }));
""")
    assert out == {"vals": ["llm", "research", "action"], "step": ["llm"], "save": True}


def test_the_form_opens_on_the_kind_that_was_picked(sandbox):  # noqa: F811
    out = _case(sandbox, {}, _KINDS + r"""
const host = hostIn();
mountTaskFields(host, { moreKinds, startKind: 'workflow' });
await tick();
console.log(JSON.stringify({ lit: lit(host), seen }));
""")
    assert out == {"lit": ["workflow"], "seen": ["mount workflow"]}


def test_the_kinds_are_the_modules_that_already_own_them():
    """No second copy of a rule: the summon form, the workflow API and the
    check-ins each have one home, and this file only mounts them."""
    kinds = (JS / "tasks" / "scheduleKinds.js").read_text(encoding="utf-8")
    assert "buildSummonForm(" in kinds and "createWorkflowApi" in kinds and "mountRhythm(" in kinds
    assert not re.search(r"['\"`]/api/", kinds)
    hall = (JS / "agents" / "agentsWindow.js").read_text(encoding="utf-8")
    assert hall.count("Api.hireAgent(") == 1 and hall.count("Api.tryAgent(") == 1
    pane = (JS / "apolloPane.js").read_text(encoding="utf-8")
    assert pane.count("'Quiet hours'") == 1 and pane.count("_rhythmForm(") == 3


def test_the_kinds_follow_the_tool_switches():
    out = _node("""
const K = await import('./static/js/tasks/scheduleKinds.js');
const vals = (off) => K.scheduleKinds({ shown: (k) => !off.includes(k) }).map((k) => k.val);
console.log(JSON.stringify([vals([]), vals(['workbench']), vals(['agents', 'assistant'])]));
process.exit(0);
""")
    assert out == [["agent", "workflow", "checkins"], ["agent", "checkins"], ["workflow"]]


# ── one word for each idea ──────────────────────────────────────────────────

def test_autopilot_is_the_hosts_word_and_a_board_has_auto_start():
    view = (JS / "boardsView.js").read_text(encoding="utf-8")
    code = "\n".join(ln for ln in view.splitlines() if not ln.strip().startswith("//"))
    assert "Autopilot" not in code
    assert "Auto-start is on" in code
    from src.boards import service
    with pytest.raises(service.BoardRefused, match="Auto-start"):
        service._one_of("sometimes", service.AUTOPILOT, "Auto-start")


def test_a_procedure_is_called_a_playbook_where_people_read_it():
    hall = (JS / "agents" / "agentsWindow.js").read_text(encoding="utf-8")
    assert "Read its playbook" in hall and "Read its runbook" not in hall
    for doc in ("README.md", "docs/capabilities.md"):
        assert "runbook" not in (ROOT / doc).read_text(encoding="utf-8").lower()
    assert "41 sheets" not in (ROOT / "docs/setup.md").read_text(encoding="utf-8")
