# SPDX-License-Identifier: AGPL-3.0-or-later
"""A goal's lead learns what the person wants first, and opens a skill for
each kind of work it does.

The owner's Keystone test (2026-12-05): Apollo "should almost always try to
gather if-not infer the intent/vision by researching extensively the topic,
gathering notes etc.. using skills for design/implementation/testing etc. The
whole loop. Apollo should be able to completely concept to deployment if the
user so wants it to be."

Before this, a written lead's runbook began "Read the goal and its brief, and
decide the few steps it takes", nothing asked it to research what the goal is
for, and its kit had no way to open a skill: `use_skill`, the read-only tool
that reaches the shipped library (`clarify-the-goal`,
`design-a-web-interface`, `build-a-web-page`, `test-a-web-page`,
`qa-a-change`, ...), was offered in chat and to no lead. Checked here, with
the real `goal_lead.py`, the goal suite's world and the real `use_skill`:
  * a lead's first call opens on learning the intent, says to open a skill for
    each kind of work and test before reporting, and is offered `use_skill`;
  * Apollo's own steps for a lead come after those, and a kit without
    `use_skill` is never told to use it;
  * opening a skill is a read: it needs no yes;
  * the library answers a lead's search for design, building and testing;
  * the first call still fits a light model: one date note, not two, pays for
    the new lines, and the whole stays under the cap the owner's Cybertooth
    test set.
"""
from __future__ import annotations

import json

import pytest

from src.apollo import goal_lead as G
from src.model_context import estimate_tokens
from tests.helpers.apollo_world import goal_world, plan, report  # noqa: F401  (fixture)

KEYSTONE = "Design and build the Keystone Inc website"
DATE = "## Current date and time"


def _first_call(w, name):
    for h in w.heard:
        if h["who"] == name and h["run"] == 0 and h["turn"] == 0:
            return h["messages"]
    raise AssertionError(f"{name} never ran")


@pytest.mark.asyncio
@pytest.mark.parametrize("supports", [False, None], ids=["fenced", "undeclared"])
async def test_a_lead_learns_the_intent_first_and_is_offered_the_skills(goal_world, monkeypatch, supports):
    monkeypatch.setattr("src.agent_loop._endpoint_declared_supports", lambda *args: supports)
    w = goal_world
    w.says("Design lead", [plan("Learn what Keystone wants", done=1), report("Done.")])
    await w.go(KEYSTONE)
    told = w.told("Design lead")
    assert f"1. {G.INTENT_STEP}" in told
    assert f"2. {G.SKILLS_STEP}" in told
    first = next(h for h in w.heard if h["who"] == "Design lead")
    if supports is False:
        assert not first["tools"]
        assert "```use_skill```" in told, "the lead can open the skill its runbook names"
    else:
        # The short prompt for an undeclared endpoint leaves descriptions
        # to its accompanying schemas. Check the actual first request.
        assert "use_skill" in first["tools"]


@pytest.mark.asyncio
async def test_the_first_call_carries_one_date_note_and_still_fits_a_light_model(goal_world):
    w = goal_world
    w.says("Design lead", [plan("Learn what Keystone wants", done=1), report("Done.")])
    await w.go(KEYSTONE)
    sent = _first_call(w, "Design lead")
    notes = [m for m in sent if m.get("role") == "user" and DATE in str(m.get("content") or "")]
    # Measured before: two, the scheduler's (in the task's time zone) and the
    # agent loop's own, about 110 tokens each.
    assert len(notes) == 1, [m["content"][:200] for m in notes]
    # `git` joined the lead's kit (2026-12-07, the owner's ask): about 280 more.
    # How a reply is drawn (`src/chat_formatting.py`, 2026-12-08, the owner's
    # ask for every model): about 220 more, 4,843 measured; with callouts,
    # footnotes and file names in it (the same day), about 30 more.
    # Charts, diagram kinds, folded callouts and <kbd> (2026-12-09, the
    # owner's "graphs as well"): about 100 more, 4,980 measured.
    # A lead researching for itself (`DR-4`, 2026-12-10, the owner's ask: the
    # fleet tool's research action and the line that says to use it): about
    # 80 more, 5,060 measured.
    assert estimate_tokens(sent) < 5_130, estimate_tokens(sent)


def test_apollos_own_steps_come_after_learning_the_intent(monkeypatch):
    monkeypatch.setattr("src.apollo.lead.pick_lead", lambda owner, text, **k: None)
    m = G.write("ada", "0123456789abcdef0123456789abcdef", title="Build the Keystone site",
                spec={"name": "Site builder", "steps": ["1. Scaffold the site", "2. Deploy it"],
                      "tools": ["read_file", "write_file", "use_skill"]})
    lines = m.runbook.splitlines()
    assert lines[:4] == [f"1. {G.INTENT_STEP}", f"2. {G.SKILLS_STEP}",
                         "3. Scaffold the site", "4. Deploy it"]
    assert lines[-2:] == [f"5. {G.KEEP_STEPS[0]}", f"6. {G.KEEP_STEPS[1]}"]


def test_a_kit_with_no_way_to_open_a_skill_is_never_told_to_open_one(monkeypatch):
    monkeypatch.setattr("src.apollo.lead.pick_lead", lambda owner, text, **k: None)
    m = G.write("ada", "fedcba9876543210fedcba9876543210", title="Build the Keystone site",
                spec={"tools": ["read_file", "write_file"]})
    assert "use_skill" not in m.runbook and G.INTENT_STEP in m.runbook


def test_the_plain_lead_holds_use_skill_and_opening_a_skill_needs_no_yes():
    from src.agents.hires import tool_effects
    kit = G._kit(None)
    assert "use_skill" in kit
    table = G._effects(kit)
    assert {table[e] for e in tool_effects("use_skill")} == {"allow"}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind, skill", [
    ("design a web interface", "design-a-web-interface"),
    ("build a web page", "build-a-web-page"),
    ("test a web page", "test-a-web-page"),
])
async def test_the_library_answers_a_leads_search_for_each_kind_of_work(kind, skill, monkeypatch):
    """The search offers what this person's turns may call. A person whose
    file tools run (the owner's own install) has `read_file` and `edit_file`
    among them, which `build-a-web-page` needs; the test's person has no
    workstation, so the lead's own kit is added to what they hold."""
    from src.agent_loop import skill_toolsets_for_owner
    from src.tools import system
    from src.tools.system import do_use_skill
    standing = list(skill_toolsets_for_owner("ada") or [])
    monkeypatch.setattr(system, "_use_skill_toolsets", lambda owner: standing + list(G.DEFAULT_TOOLS))
    found = await do_use_skill(json.dumps({"query": kind}), owner="ada")
    assert f"`{skill}`" in found["results"], found
    opened = await do_use_skill(json.dumps({"name": skill}), owner="ada")
    assert opened.get("skill") == skill and "## " in opened["results"]
