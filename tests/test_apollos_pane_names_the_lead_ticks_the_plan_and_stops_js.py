# SPDX-License-Identifier: AGPL-3.0-or-later
"""Apollo's pane names the lead, ticks its plan, stops a goal and says things once.

The owner's quality bar for Apollo (brief, 2026-11-25): "no duplicate labels",
"every control does something visible within a second", and approvals that
"appear only for speaking in his name, spending, deleting, or anything
irreversible". What the pane did instead: a goal's task view printed its lead's
raw id (`goal-<twenty hex>`), a card said only "Waiting for your OK to use
bash." without the command, a goal that was running had no way to be stopped
from the pane, and the docked pane said "Idle" three times, one above the other.

Driven under node against a stubbed server, on the pane's own module.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_tool_effect_surfaces_js import _make_sandbox, _run  # noqa: E402
from test_apollos_pane_shows_the_work_and_what_it_knows_js import PANE, _PREAMBLE, _SHIM, _STUBS  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

_GOAL = (
    "const PLAN = [{ text: 'Refresh the package lists', done: true }, { text: 'Install Docker', done: false }];\n"
    "const GOAL = T('g1', 'working', { title: 'Install Docker', lead_agent: 'goal-0123456789abcdef0123', lead_name: 'Ops lead',\n"
    "  hire_id: 'h1', session_id: 's1', next_step: 'Ops lead is on it.', run: { status: 'going' },\n"
    "  progress: { plan: PLAN, plan_done: 1, tokens: 9000, runs: 1, note: null } });\n"
    "const TEAM = { goal_id: 'g1', tokens: 9000, messages: [], members: [\n"
    "  { id: 'g1', title: 'Install Docker', state: 'working', parent_id: null, lead: GOAL.lead_agent, lead_name: 'Ops lead', depth: 0 }] };\n"
    "const open = async (goal, team = TEAM) => {\n"
    "  routes['GET /api/apollo/tasks'] = () => [200, { tasks: [goal] }];\n"
    "  routes['GET /api/apollo/tasks/*'] = (m, u) => (u.endsWith('/team') ? [200, team] : u.endsWith('/chat')\n"
    "    ? [200, { task_id: goal.id, session_id: 's1', title: goal.title, lead: 'Ops lead', state: goal.state }] : [200, goal]);\n"
    "  routes['GET /api/history/*'] = () => [200, { history: [] }];\n"
    "  routes['POST /api/apollo/tasks/*'] = () => [200, { ...goal, stopped_runs: 1 }];\n"
    "  routes['PATCH /api/apollo/tasks/*'] = (m, u, b) => [200, { ...goal, ...b }];\n"
    "  P.openApolloPane();\n"
    "  await settle();\n"
    "  all(pane(), 'apo-row-b')[0].click();\n"
    "  await settle(30);\n"
    "};\n"
)


@pytest.fixture(scope="module")
def box(tmp_path_factory):
    return _make_sandbox(tmp_path_factory.mktemp("apollopanelead"), PANE, _SHIM, _STUBS)


def _case(box, script):
    return _run(box, _PREAMBLE + _GOAL, script + "\nP.closeApolloPane();\n")


def test_a_goals_view_names_its_lead_ticks_its_plan_and_counts_its_tokens(box):
    o = _case(box, """
        await open(GOAL);
        const p = pane();
        const facts = all(p, 'apo-fact').map((f) => [text(all(f, 'apo-fact-k')[0]), text(all(f, 'apo-fact-v')[0])]);
        out({ facts, state: text(all(all(p, 'apo-task-h')[0], 'apo-row-s')[0]),
              plan: text(all(all(p, 'apo-task-plan')[0], 'apo-sec-t')[0]),
              ticks: all(p, 'apo-tick').map((li) => [text(all(li, 'apo-tick-t')[0]), li._classes().includes('is-done'),
                                                     li.getAttribute('aria-label')]),
              stop: !!button(p, 'Stop'), again: !!button(p, 'Run again'), done: !!button(p, 'Mark done') });
    """)
    assert ["Lead", "Ops lead"] in o["facts"], o["facts"]
    assert not any("goal-0123456789abcdef0123" in v for _k, v in o["facts"]), "the lead's id is never shown"
    assert ["Tokens so far", "9k"] in o["facts"]
    assert o["state"] == "Working"
    assert o["plan"] == "Plan · 1 of 2 done"
    assert o["ticks"] == [["Refresh the package lists", True, "Done: Refresh the package lists"],
                          ["Install Docker", False, "To do: Install Docker"]]
    assert o["stop"] is True and o["again"] is False and o["done"] is False


def test_a_goals_view_counts_its_whole_teams_tokens_as_its_board_does(box):
    o = _case(box, """
        await open(GOAL, { ...TEAM, tokens: 13200 });
        out({ facts: all(pane(), 'apo-fact').map((f) => [text(all(f, 'apo-fact-k')[0]), text(all(f, 'apo-fact-v')[0])]) });
    """)
    assert ["Tokens so far", "13.2k"] in o["facts"], o["facts"]


def test_a_goal_parked_on_a_card_reads_so_and_one_with_no_plan_shows_none(box):
    o = _case(box, """
        await open({ ...GOAL, run: { status: 'asking' }, progress: { plan: [], tokens: 0 } }, { ...TEAM, tokens: 0 });
        const p = pane();
        out({ state: text(all(all(p, 'apo-task-h')[0], 'apo-row-s')[0]), plans: all(p, 'apo-task-plan').length,
              keys: all(p, 'apo-fact-k').map(text) });
    """)
    assert o["state"] == "Waiting for your OK"
    assert o["plans"] == 0 and "Tokens so far" not in o["keys"]


def test_a_goals_view_holds_the_card_it_waits_on_and_answers_it_there(box):
    """Audit row 5.13: the goal's view said it was waiting and showed no card."""
    o = _case(box, """
        const card = (id, task_id, detail) => ({ task_id, title: 'Install Docker', lead: 'Ops lead', run_task_id: 'rt-' + id,
          run_id: 'r-' + id, approval_id: id, tool: 'bash', question: 'Install Docker: allow bash?', why: '', detail });
        routes['GET /api/apollo/approvals'] = () => [200, { approvals: [
          card('ap1', 'c1', 'sudo apt-get install -y docker.io'), card('ap9', 'other-goal', 'rm -rf ~/elsewhere')] }];
        routes['POST /api/tasks/*'] = () => [200, { ok: true }];
        const team = { ...TEAM, members: [{ ...TEAM.members[0], state: 'waiting' },
          { id: 'c1', title: 'Run apt', state: 'working', parent_id: 'g1', lead: 'goal-op', lead_name: 'Workstation operator', via: 'delegate', depth: 1 }] };
        await open({ ...GOAL, state: 'waiting', run: { status: 'none' } }, team);
        const cards = all(pane(), 'apo-approval');
        const what = cards.map((c) => text(all(c, 'apo-need-what')[0]));
        button(cards[0], 'Allow once').click();
        await settle();
        out({ what, writes: sent.filter((s) => s.method !== 'GET').map((s) => [s.url, s.body]) });
    """)
    assert o["what"] == ["sudo apt-get install -y docker.io"], "its own team's card, and no other goal's"
    assert o["writes"] == [["/api/tasks/rt-ap1/runs/r-ap1/answer", {"approval_id": "ap1", "decision": "approve_task"}]]


def test_stop_reaches_the_goal_from_the_pane_while_a_teammate_under_it_works(box):
    o = _case(box, """
        const waiting = { ...GOAL, state: 'waiting', run: { status: 'none' } };
        const team = { ...TEAM, members: [{ ...TEAM.members[0], state: 'waiting' },
          { id: 'c1', title: 'Run apt', state: 'working', parent_id: 'g1', lead: 'goal-op', lead_name: 'Workstation operator', via: 'delegate', depth: 1 }] };
        await open(waiting, team);
        const before = { stop: !!button(pane(), 'Stop'), again: !!button(pane(), 'Run again') };
        button(pane(), 'Stop').click();
        await settle();
        out({ before, writes: sent.filter((s) => s.method !== 'GET').map((s) => [s.method, s.url]), toasts });
    """)
    assert o["before"] == {"stop": True, "again": False}, "Run again would start the lead beside its own teammate"
    assert o["writes"] == [["POST", "/api/apollo/tasks/g1/stop"]]
    assert "Stopped. Nothing more runs on it until you say." in o["toasts"]


def test_mark_done_takes_a_goal_that_asks_as_done_with_what_its_lead_said(box):
    o = _case(box, """
        await open({ ...GOAL, state: 'needs_you', run: { status: 'none' }, next_step: 'Docker 29.1.3 is installed.',
                     question: 'Ops lead answered without using a tool. Take that as done, or run it again?' },
                   { ...TEAM, members: [{ ...TEAM.members[0], state: 'needs_you' }] });
        const acts = all(pane(), 'apo-task-acts')[0];
        const words = buttons(acts).map((b) => b.textContent);
        button(pane(), 'Mark done').click();
        await settle();
        out({ words, writes: sent.filter((s) => s.method !== 'GET').map((s) => [s.method, s.url, s.body]), toasts });
    """)
    assert o["words"][:2] == ["Mark done", "Run again"]
    assert o["writes"] == [["PATCH", "/api/apollo/tasks/g1", {"state": "done", "outcome": "Docker 29.1.3 is installed."}]]
    assert "Marked done." in o["toasts"]


def test_a_second_press_in_the_pane_sends_nothing_while_the_first_is_on_its_way(box):
    """The pane's Run again, Stop and a card's Allow stayed live while their
    request was on its way, as the board's did: two presses, two runs."""
    o = _case(box, """
        await open({ ...GOAL, state: 'needs_you', run: { status: 'none' }, question: 'You stopped it. Run it again?' },
                   { ...TEAM, members: [{ ...TEAM.members[0], state: 'needs_you' }] });
        const again = button(pane(), 'Run again');
        again.click();
        const during = { disabled: again.disabled, words: again.textContent };
        again.click();
        const done = button(pane(), 'Mark done');
        await settle(30);

        const card = { task_id: 'g1', title: 'Install Docker', lead: 'Ops lead', run_task_id: 'rt1', run_id: 'r1',
                       approval_id: 'ap1', tool: 'bash', question: 'allow bash?', why: '', detail: 'rm -rf ~/old' };
        routes['GET /api/apollo/approvals'] = () => [200, { approvals: [card] }];
        routes['POST /api/tasks/*'] = () => [200, { ok: true }];
        P.closeApolloPane();
        sent.length = 0;
        await open(GOAL);
        const row = all(pane(), 'apo-approval')[0];
        const allow = button(row, 'Allow once');
        const deny = button(row, 'Deny');
        allow.click();
        const held = [allow.disabled, deny.disabled];
        deny.click();
        const stop = button(pane(), 'Stop');
        stop.click();
        const stopping = stop.textContent;
        stop.click();
        await settle(30);
        out({ during, held, stopping, starts: toasts.filter((t) => t === 'Started.' || t.includes('could not start')).length,
              writes: sent.filter((s) => s.method !== 'GET').map((s) => [s.method, s.url]) });
    """)
    assert o["during"] == {"disabled": True, "words": "Starting…"}
    assert o["held"] == [True, True] and o["stopping"] == "Stopping…"
    assert o["starts"] == 1
    assert o["writes"] == [["POST", "/api/tasks/rt1/runs/r1/answer"], ["POST", "/api/apollo/tasks/g1/stop"]]


def test_an_approval_in_the_pane_says_who_asks_and_shows_the_command(box):
    o = _case(box, """
        routes['GET /api/apollo/tasks'] = () => [200, { tasks: [GOAL] }];
        routes['GET /api/apollo/approvals'] = () => [200, { approvals: [{ task_id: 'g1', title: 'Install Docker', lead: 'Ops lead',
          run_task_id: 'rt1', run_id: 'r1', approval_id: 'ap1', tool: 'bash', question: 'Install Docker: allow bash?',
          why: 'It deletes files.', detail: 'rm -rf ~/old-docker' }] }];
        routes['POST /api/tasks/*'] = () => [200, { ok: true }];
        P.openApolloPane();
        await settle();
        const card = all(pane(), 'apo-approval')[0];
        const shown = { ask: text(all(card, 'apo-q')[0]), what: text(all(card, 'apo-need-what')[0]),
                        why: all(card, 'apo-card-line').map(text) };
        button(card, 'Allow once').click();
        await settle();
        out({ shown, writes: sent.filter((s) => s.method !== 'GET').map((s) => [s.url, s.body]) });
    """)
    assert o["shown"] == {"ask": "Ops lead wants your OK to run this command.", "what": "rm -rf ~/old-docker",
                          "why": ["It deletes files."]}
    assert o["writes"] == [["/api/tasks/rt1/runs/r1/answer", {"approval_id": "ap1", "decision": "approve_task"}]]


def test_what_apollo_is_doing_is_said_once(box):
    o = _case(box, """
        routes['GET /api/apollo/tasks'] = () => [200, { tasks: [GOAL] }];
        routes['GET /api/apollo/state'] = () => [200, { name: 'Apollo', status: { state: 'working', words: 'Working on 1' } }];
        P.openApolloPane();
        await settle();
        const p = pane();
        const said = p._walk([]).filter((n) => n.childNodes.length === 0 && n.textContent === 'Working on 1').length;
        out({ said, status: text(all(p, 'apo-status')[0]), profile: text(all(p, 'apo-who')[0]),
              talk: buttons(all(p, 'apo-talk')[0]).map((b) => b.textContent) });
    """)
    assert o["status"] == "Working on 1"
    assert o["said"] == 1, "the status line says it; the profile under it does not say it again"
    assert o["profile"] == "Apollo" and o["talk"] == ["Call", "Text"]
    # Docked, the dock's header shows the same words beside the pane's name, so
    # the line is kept for it to read and for a screen reader, and not drawn.
    css = (ROOT / "static" / "cockpit.css").read_text(encoding="utf-8")
    rule = css[css.index("html.cockpit .apo-modal.ck-docked .apo-status {"):]
    rule = rule[:rule.index("}")]
    assert "clip-path: inset(50%)" in rule and "display: none" not in rule
    dock = (ROOT / "static" / "js" / "cockpitWorkspace.js").read_text(encoding="utf-8")
    assert "$('.apo-status', node)" in dock, "the dock's header still reads the pane's status line"
    assert "ck-docked" in dock, "the class a docked surface carries has moved"


def test_cards_and_links_that_hold_more_than_one_line_are_as_tall_as_their_lines():
    """The page's `button { height: 32px }` held Apollo's multi-line buttons to
    one row: a goal's second and third lines were drawn over the card below it
    and over the next heading, and the Computer card's sentence under the card."""
    style = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
    cockpit = (ROOT / "static" / "cockpit.css").read_text(encoding="utf-8")
    assert "button { height:32px;" in style, "the page-wide rule this answers has moved"
    assert "button.apo-card { cursor: pointer; height: auto; }" in style
    assert ".apo-btn.apo-link { height: auto; min-height: 32px; overflow-wrap: anywhere; }" in style
    assert "html.cockpit .apo-goal, html.cockpit .apo-row { height: auto; min-height: 32px; }" in cockpit
