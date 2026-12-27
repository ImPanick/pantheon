# SPDX-License-Identifier: AGPL-3.0-or-later
"""A lead Apollo writes for one goal, made when the goal is made.

The owner's direction (2026-11-24): Apollo should work like Claude's Duet and
ChatGPT's Dot, with a team the way Grok runs one, "just not individual bots
assigned off rip — they can be dynamic". Until this, every goal was handed to
a saved agent picked from the roster by word match (`lead.pick_lead`), and a
goal no saved agent fit waited on a drafted agent an admin had to approve. He
was asked whether Apollo should instead write a lead for each goal that is
never saved, so it needs no approval, and said yes.

So a goal's lead is now written for that goal: a name, a one-line role, a
runbook of steps and a kit, from what Apollo says (`spec`) or from the goal
itself. It is the same file a person's own agent is (`AGENT.md`), checked by
the same rule (`workshop.check`), but it lives with the goal under
`<data>/apollo_goal_leads/<person>/<id>/`, never in the roster or the hall. It
stays with the goal as the record of who led it (a goal is closed, never
deleted). A saved agent still leads when one is named, the saved agent that
best fits the goal (`lead.pick_lead`) is named in the written lead's runbook
as the teammate to hand to, and a new saved agent still needs an admin
(`gaps.py`).

What a written lead may hold is narrower than what a person may write:
  * only tools a person could pick (`tool_policy.selectable_tool_names`), and
    never one that changes the server (`admin_change`);
  * reads are `allow`. So is the work itself — running a command, writing a
    file in the projects folder, reaching a site (`WORK_EFFECTS`) — but only
    while the person's tools run in their own workstation (`held_now`): there
    the trust ladder and Computer Use answer as they do for the person's own
    chat. Anywhere else each such step asks;
  * what can't be undone or leaves Pantheon always asks: deleting or writing
    over something, sending, and writing to the person's own stores;
  * a delegate is still cut to its parent's kit (`fleet.narrow`), so a lead
    Apollo writes never holds more than the goal above it.

The owner's brief (2026-11-25): "Agents work in the real workstation and
phone ... Approvals appear only for speaking in his name, spending, deleting,
or anything irreversible; everything else just happens." Until then a written
lead held the reading kit alone and every other effect asked, and a delegate
is cut to its lead's kit, so no agent on any goal could run a command, write a
file or look at the screen (his test: "nothing is handed off", and nothing was
done on the workstation).
"""
from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Optional

PREFIX = "goal-"
ROOT_NAME = "apollo_goal_leads"
NAME_MAX = 48
ROLE_MAX = 140
STEP_MAX = 400
STEPS_MAX = 12
TOOLS_MAX = 13

# A lead with no kit named gets the working kit: look things up, keep a plan,
# and do the work in the person's workstation — its shell, its files and its
# screen. `READING_TOOLS` is the part of it that only looks.
READING_TOOLS = ("web_search", "web_fetch", "read_file", "ls", "update_plan", "use_skill")
# `git` (2026-12-07, the owner: "use git when available and when directed"):
# its commits are the workspace's own writes; a push or a pull request reaches
# outside, so the lead's table asks before either (`_effects`).
WORK_TOOLS = ("bash", "write_file", "edit_file", "grep", "glob", "computer", "git")
DEFAULT_TOOLS = READING_TOOLS + WORK_TOOLS
READ_EFFECTS = frozenset({"read_private", "read_public", "read_workspace", "brokered_network_read",
                          "user_interaction", "ui_side_effect"})
# The work itself. `allow` in the lead's table, which hands the question to
# the trust ladder and Computer Use; `held_now` turns each back into `ask`
# for a person whose tools don't run in their own workstation.
WORK_EFFECTS = frozenset({"execute_code", "write_workspace", "network_egress"})
ALLOWED_EFFECTS = READ_EFFECTS | WORK_EFFECTS
BARRED_EFFECTS = frozenset({"admin_change"})

# The owner's test on Keystone (2026-12-05): a lead should "almost always try
# to gather if-not infer the intent/vision by researching extensively the
# topic, gathering notes etc.. using skills for design/implementation/testing
# etc. The whole loop." So every written lead starts by learning what the
# person wants, and opens the skill for each kind of work it does: the
# library ships `clarify-the-goal`, `design-a-web-interface`,
# `build-a-web-page`, `test-a-web-page`, `qa-a-change` and the rest, which
# `use_skill` reaches (read-only) and no lead was offered.
# `DR-4` (the owner, 2026-12-10): a lead researches outside sources itself
# "without talking to the user about the task if it can source the info
# itself", for design inspiration and the like.
INTENT_STEP = ("First learn what the person wants: read the goal, its brief and any project it names, "
               "research the subject (fleet research, or web_search; ask only what no source can "
               "tell you), and put the intent and what done looks like in your plan.")
SKILLS_STEP = ("For each kind of work (design, building, testing, deploying), open its skill with "
               "use_skill and follow it; test what you build before you report it.")
OPEN_STEPS = (INTENT_STEP, SKILLS_STEP)

DEFAULT_STEPS = (
    *OPEN_STEPS,
    "Do each step with the tools you have, and stop as soon as the goal is met.",
    "When a part needs something you can't do, hand it to a teammate with the fleet tool, "
    "with a brief that says what done looks like.",
    "Decide what you can; escalate the person's calls with the fleet tool and end the run.",
    "Never send, pay, delete or change settings without the person's yes.",
)

# Every written lead ends with these, whatever steps Apollo gave it.
KEEP_STEPS = DEFAULT_STEPS[-2:]

_ID_RE = re.compile(r"goal-[0-9a-f]{20}")   # a goal's uuid, so no named agent can collide


# Where every person's goal leads go when no data dir is passed; None is
# `<DATA_DIR>/apollo_goal_leads`. Tests give each test a folder of its own.
BASE_DIR: Optional[str] = None


def root(owner: Optional[str], data_dir: Optional[str] = None) -> str:
    """Where this person's goal leads live: beside, never inside, their roster."""
    from src.constants import DATA_DIR
    from src.workstation_access import workstation_owner
    from workstation.protocol import project_folder
    base = os.path.join(data_dir, ROOT_NAME) if data_dir else (BASE_DIR or os.path.join(DATA_DIR, ROOT_NAME))
    return os.path.join(base, project_folder(workstation_owner(owner)))


def lead_id(task_id: Any) -> str:
    """The lead's id for a goal: the goal's id, so one goal has one lead."""
    return PREFIX + re.sub(r"[^0-9a-f]", "", str(task_id or "").lower())[:20]


def is_goal_lead(agent_id: Any) -> bool:
    return bool(_ID_RE.fullmatch(str(agent_id or "")))


def _path(owner: Optional[str], agent_id: str, data_dir: Optional[str]) -> str:
    from src.agents.catalogue import MANIFEST_NAME
    return os.path.join(root(owner, data_dir), agent_id, MANIFEST_NAME)


def _line(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit].strip()


def _kit(asked: Any) -> List[str]:
    """The tools a written lead may hold, from what Apollo asked for."""
    from src.agents.hires import tool_effects
    from src.tool_policy import selectable_tool_names
    known = set(selectable_tool_names())
    names = asked if isinstance(asked, (list, tuple)) and asked else DEFAULT_TOOLS
    kit: List[str] = []
    for name in names:
        name = str(name or "").strip()
        if name in known and name not in kit and not (set(tool_effects(name)) & BARRED_EFFECTS):
            kit.append(name)
    return kit[:TOOLS_MAX]


def _effects(kit: List[str]) -> Dict[str, str]:
    from src.agents.hires import tool_effects
    table: Dict[str, str] = {}
    for name in kit:
        for eff in tool_effects(name):
            table[eff] = "allow" if eff in ALLOWED_EFFECTS else "ask"
    return table


def held_now(owner: Optional[str], agent_id: Any, effects: Dict[str, str]) -> Dict[str, str]:
    """A written lead's table as its run is held to it now: the work effects
    stay `allow` only while this person's shell and file tools run in their
    own workstation (`workstation_access.routes_tools`), and ask anywhere
    else. Any other agent's table, and a `never`, are answered as they are.

    Asked when a run is planned and when a hand-off's ceiling is taken, never
    kept in the file: an admin who switches the workstation off changes the
    answer for the lead's next run."""
    if not is_goal_lead(agent_id):
        return effects
    try:
        from src.workstation_access import routes_tools
        inside = bool(routes_tools(owner))
    except Exception:
        inside = False
    if inside:
        return effects
    return {e: ("ask" if (e in WORK_EFFECTS and r == "allow") else r) for e, r in effects.items()}


def _steps(asked: Any) -> List[str]:
    if isinstance(asked, str):
        asked = [s for s in re.split(r"\n+", asked)]
    steps = [_line(re.sub(r"^\s*\d+[.)]\s*", "", str(s)), STEP_MAX) for s in (asked or []) if str(s or "").strip()]
    steps = [s for s in steps if s][:STEPS_MAX]
    return steps or list(DEFAULT_STEPS)


def _fit_line(fit: Any) -> Optional[str]:
    """A step naming the saved agent that best fits the goal, for the lead to hand to."""
    if not isinstance(fit, dict) or not fit.get("id"):
        return None
    name = _line(fit.get("name") or fit["id"], NAME_MAX)
    return _line(f"{name} ({fit['id']}) is a saved agent that fits this goal; hand it the part it does "
                 f"well with the fleet tool rather than doing that part yourself.", STEP_MAX)


# A written lead's name says what kind of lead it is, in two words. The owner's
# test (2026-11-25) showed "Lead: <the goal's title>" on every card, the rail
# and the chat, the title said again in each place. The goal's title already
# says what; the lead's name says who. First match wins; "Goal lead" otherwise.
ROLE_NAMES = (
    ("Research lead", r"research|find|look\s*up|compare|investigat\w*|stud(y|ies)|survey|analy[sz]\w*|review"),
    ("Writing lead", r"write|draft|blog|post|e-?mail|docs?|document\w*|readme|copy|letter|essay"),
    ("Design lead", r"design|ui|ux|layout|mock-?ups?|theme|logo|style"),
    ("Ops lead", r"deploy\w*|server|renew\w*|certificate|backups?|install\w*|upgrade|network|dns|vm|docker|ci"),
    ("Build lead", r"code|fix|bugs?|build|implement|refactor|tests?|script|repo|feature|app"),
    ("Data lead", r"data|report|chart|metrics?|csv|spreadsheet|numbers|budget"),
    ("Planning lead", r"plan|schedule|organi[sz]e|roadmap|trip|event|prepare|prep"),
)
_ROLE_RES = tuple((name, re.compile(rf"\b(?:{words})\b", re.I)) for name, words in ROLE_NAMES)


OLD_NAME_PREFIX = "Lead: "


def role_name(title: Any, brief: Any = None) -> str:
    """A short name for a goal's lead, from what the goal is about."""
    for text in (_line(title, 200), _line(brief, 2000)):
        for name, pattern in _ROLE_RES:
            if text and pattern.search(text):
                return name
    return "Goal lead"


def fields(task_id: Any, *, title: Any, brief: Any = None, spec: Any = None, fit: Any = None) -> Dict[str, Any]:
    """The lead's fields, from Apollo's `spec` ({name, role, steps, tools}) and
    the goal. `fit` is the saved agent that best fits it (`lead.pick_lead`),
    named in the runbook as the teammate to hand to."""
    spec = spec if isinstance(spec, dict) else {}
    title = _line(title, 200) or "this goal"
    name = _line(spec.get("name"), NAME_MAX) or role_name(title, brief)
    role = _line(spec.get("role"), ROLE_MAX) or _line(f"Leads the goal “{title}” to done.", ROLE_MAX)
    kit = _kit(spec.get("tools"))
    from src import vm_request
    if "computer" not in kit and vm_request.brief_asks(title, brief):
        kit = kit[:TOOLS_MAX - 1] + _kit(["computer"])   # `B2761`: the work is on the VM's screen
    return {"id": lead_id(task_id), "name": name, "tagline": role, "section": "personal-home",
            "icon": "bot", "inputs": [], "triggers": [{"on": "hand"}], "tools": kit,
            "delivers": [{"kind": "answer"}], "effects": _effects(kit),
            "budget": {"runs_per_day": 24, "max_steps": 30, "max_minutes": 20},
            "memory": "own", "runbook": _runbook(spec.get("steps"), fit, kit)}


def _runbook(asked: Any, fit: Any, kit: Any = DEFAULT_TOOLS) -> List[str]:
    """Learning the intent and opening skills first, then Apollo's steps (or
    the plain ones), the saved agent to hand to, and always the two that keep
    a yes the person's. The skills step only where the kit can open one."""
    steps = [s for s in _steps(asked) if s not in OPEN_STEPS]
    head = [INTENT_STEP] + ([SKILLS_STEP] if "use_skill" in (kit or ()) else [])
    tail = [line for line in (_fit_line(fit), *KEEP_STEPS) if line and line not in steps]
    return head + steps[:STEPS_MAX - len(head) - len(tail)] + tail


def _best_fit(owner: Optional[str], title: Any, brief: Any) -> Optional[Dict[str, Any]]:
    """The saved agent that best fits the goal, or None. A roster that can't
    be read leaves the lead to work alone; it never stops the goal."""
    try:
        from src.apollo.lead import pick_lead
        return pick_lead(owner, " ".join(x for x in (_line(title, 200), _line(brief, 2000)) if x))
    except Exception:
        return None


def write(owner: Optional[str], task_id: Any, *, title: Any, brief: Any = None, spec: Any = None,
          data_dir: Optional[str] = None):
    """Write the goal's lead and answer its manifest, or None when even the
    plain lead can't be written (the goal then starts led by Apollo)."""
    from src.agents import workshop
    from src.agents.manifest import ManifestRefused
    text = None
    m = None
    fit = _best_fit(owner, title, brief)
    for attempt in (spec, None):            # what Apollo asked for, then the plain lead
        try:
            text = workshop.render(fields(task_id, title=title, brief=brief, spec=attempt, fit=fit))
            m = workshop.check(text)
            break
        except ManifestRefused:
            text = m = None
    if m is None:
        return None
    path = _path(owner, m.id, data_dir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)
    workshop._forget(path)
    return get(owner, m.id, data_dir=data_dir)


def get(owner: Optional[str], agent_id: Any, *, data_dir: Optional[str] = None):
    """This person's goal lead by id, or None."""
    if not is_goal_lead(agent_id):
        return None
    from src.agents.catalogue import _read
    from src.agents.manifest import Manifest
    got = _read(_path(owner, str(agent_id), data_dir), "own")
    if not (isinstance(got, Manifest) and got.id == agent_id):
        return None
    if got.name.startswith(OLD_NAME_PREFIX):
        # A lead written before short names (2026-11-25) answers to its role
        # name too, so a goal already under way stops saying its title twice.
        from dataclasses import replace
        got = replace(got, name=role_name(got.name[len(OLD_NAME_PREFIX):]))
    return got

