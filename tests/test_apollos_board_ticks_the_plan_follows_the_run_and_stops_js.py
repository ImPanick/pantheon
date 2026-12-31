# SPDX-License-Identifier: AGPL-3.0-or-later
"""Apollo's board shows the lead's plan as ticks, the run as it goes, and stops.

The owner's brief (2026-11-25): the goal board carries "the goal, its lead, the
plan as checkable steps, the agents on it ... spend against budget, and what is
waiting on you", and "every control does something visible within a second".
What he saw instead: "Working with 0 tokens, the plan is just the goal, and
nothing is handed off."

The engine now keeps the lead's plan, its tokens and its run for the board
(`tests/test_a_goals_board_reads_its_leads_plan_tokens_and_run.py`). These are
the board's own half, under node against a stubbed server:

  * the plan is the lead's own steps, ticked as it ticks them, not the goal
    again;
  * *On it now* follows whoever is working, the lead or the teammate it handed
    the work to, in plain words, and moves between the deck's polls;
  * the tokens used are shown on any model, and never go back down;
  * Stop reaches the whole goal while anyone on it works, and Mark done takes
    a goal that asks as done in one press;
  * a goal waiting on a card says so instead of Working, and the card says who
    asks, to do what, and shows the exact command;
  * a poll never wipes an answer being typed, on the board or under Needs you.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_tool_effect_surfaces_js import _make_sandbox, _run  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DECK = ROOT / "static" / "js" / "apolloDeck.js"

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

_WORLD = r"""
export const PLAN = [
  { text: 'Refresh the package lists with apt', done: true },
  { text: 'Install Docker from the Ubuntu archive', done: true },
  { text: 'Check docker --version and report', done: false },
];
export const GOAL = { id: 'g1', title: 'Install Docker', state: 'working', lead_agent: 'goal-lead-1', lead_name: 'Ops lead',
  hire_id: 'h1', next_step: 'Ops lead is on it.', spent_tokens: 0, budget_limit: null,
  progress: { plan: PLAN, plan_done: 2, tokens: 9000, runs: 1, note: null }, run: { status: 'going' },
  updated_at: '2026-11-25T09:10:00Z', created_at: '2026-11-25T09:00:00Z' };
export const SOLO = { goal_id: 'g1', tokens: 9000, messages: [],
  members: [{ id: 'g1', title: 'Install Docker', state: 'working', parent_id: null, lead: 'goal-lead-1', lead_name: 'Ops lead',
              depth: 0, progress: { plan: PLAN, plan_done: 2, tokens: 9000 } }] };
export const HANDED = { goal_id: 'g1', tokens: 13200,
  members: [
    { id: 'g1', title: 'Install Docker', state: 'waiting', parent_id: null, lead: 'goal-lead-1', lead_name: 'Ops lead', depth: 0,
      progress: { plan: PLAN, plan_done: 2, tokens: 9000 } },
    { id: 'c1', title: 'Run apt and install docker.io', state: 'working', parent_id: 'g1', lead: 'goal-lead-2',
      lead_name: 'Workstation operator', via: 'delegate', depth: 1,
      progress: { plan: [{ text: 'Run apt-get update', done: true }, { text: 'Install docker.io', done: false }], tokens: 4200 } },
  ],
  messages: [{ id: 'm1', kind: 'delegate', task_id: 'g1', child_id: 'c1', from: 'goal-lead-1', to: 'goal-lead-2',
               body: 'Run apt and install docker.io', at: '2026-11-25T09:05:00Z' }] };
export const LIVE = { status: 'going', run_id: 'r1', run_task_id: 'rt1', words: '', saying: 'Refreshing the lists now.',
  thinking: false, streamed_tokens: 300, model: 'local-model',
  steps: [
    { tool: 'update_plan', detail: '{"plan": "- [x] Refresh the package lists with apt"}', status: 'ok', output: '' },
    { tool: 'fleet', detail: '{"action": "delegate", "brief": "Run apt"}', status: 'ok', output: '' },
    { tool: 'bash', detail: 'sudo apt-get update', status: 'running', output: '' },
  ] };
"""

_SHIM = _WORLD + r"""
import { installDom } from './dom.js';
export const document = installDom();
export const log = { calls: [], toasts: [] };
export const server = { tasks: [], approvals: [], team: null, live: {}, made: null };
globalThis.fetch = async (url, opts = {}) => {
  const method = opts.method || 'GET';
  const body = opts.body ? JSON.parse(opts.body) : undefined;
  log.calls.push({ method, url, body });
  let out = {};
  if (url.startsWith('/api/apollo/tasks?')) out = { tasks: server.tasks };
  else if (url.startsWith('/api/apollo/approvals')) out = { approvals: server.approvals };
  else if (url.endsWith('/team')) out = server.team;
  else if (url.endsWith('/run')) out = server.live[url.split('/').slice(-2)[0]] || { status: 'none', steps: [] };
  else if (url.endsWith('/stop')) out = { stopped_runs: 2 };
  else if (url.endsWith('/answer')) out = { started: true };
  else if (method === 'PATCH') out = { ok: true };
  else if (method === 'POST' && url === '/api/apollo/tasks') out = server.made || {};
  else if (url.startsWith('/api/apollo/tasks/')) out = server.tasks.find((t) => url.endsWith(t.id)) || {};
  return { ok: true, status: 200, json: async () => out };
};
export function settle(n = 20) {
  let p = Promise.resolve();
  for (let i = 0; i < n; i++) p = p.then(() => new Promise((r) => setTimeout(r, 0)));
  return p;
}
export const wait = (ms) => new Promise((r) => setTimeout(r, ms));
export function page() {
  const cc = document.createElement('main'); cc.id = 'chat-container';
  const hist = document.createElement('div'); hist.id = 'chat-history';
  cc.appendChild(hist);
  document.body.appendChild(cc);
  return { cc, hist };
}
export const texts = (root, cls) => root.querySelectorAll(cls).map((n) => n.textContent);
export const button = (root, words) => root.querySelectorAll('.apo-btn').find((b) => b.textContent === words) || null;
"""

_STUBS = {
    "ui.js": "import { log } from './shim.js';\nexport default { showToast: (m) => log.toasts.push(m) };\n",
    "apolloSpaces.js": (
        "export function currentSpace() { return null; }\n"
        "export function spaceParam() { return 'top'; }\n"
        "export function onSpaceChange() { return () => {}; }\n"
    ),
    "apolloTaskChat.js": (
        "import { document } from './shim.js';\n"
        "export function createTaskChat(id) {\n"
        "  const el = document.createElement('section'); el.className = 'tc-stub';\n"
        "  return { el, taskId: String(id), destroy() { el.remove(); } };\n"
        "}\n"
        "export function popOutTaskChat() {}\n"
    ),
}

_MODEL = ("import { GOAL, SOLO, HANDED, LIVE, PLAN } from './shim.js';\n"
          "const M = await import('./apolloDeckModel.js');\n"
          "const out = (o) => console.log(JSON.stringify(o));\n")

_PREAMBLE = (
    "import { document, log, server, settle, wait, page, texts, button, GOAL, SOLO, HANDED, LIVE, PLAN } from './shim.js';\n"
    "const D = await import('./apolloDeck.js');\n"
    "const out = (o) => console.log(JSON.stringify(o));\n"
    "const P = page();\n"
    "const board = () => document.getElementById('apollo-deck').querySelector('.apo-deck-board');\n"
    "const needs = () => document.getElementById('apollo-deck').querySelector('.apo-deck-needs');\n"
    "const section = (title) => board().querySelectorAll('.apo-deck-sec')"
    ".find((s) => !s.hidden && s.querySelector('.apo-deck-sec-t').textContent.startsWith(title));\n"
)


@pytest.fixture(scope="module")
def box(tmp_path_factory):
    return _make_sandbox(tmp_path_factory.mktemp("apolloboard"), DECK, _SHIM, _STUBS)


# ── the words ──────────────────────────────────────────────────────────────

def test_the_plan_is_the_leads_own_steps_and_how_many_are_ticked(box):
    o = _run(box, _MODEL, """
        out({ ticks: M.planTicks(GOAL), none: M.planTicks({ id: 'x' }),
              team: M.planSteps(HANDED).map((s) => [s.owner, s.plan]) });
    """)
    assert o["ticks"]["words"] == "2 of 3 done" and (o["ticks"]["done"], o["ticks"]["of"]) == (2, 3)
    assert [s["done"] for s in o["ticks"]["steps"]] == [True, True, False]
    assert o["none"] == {"steps": [], "done": 0, "of": 0, "words": ""}
    assert o["team"] == [["Ops lead", "2 of 3 done"], ["Workstation operator", "1 of 2 done"]]


def test_a_goal_parked_on_a_card_in_line_or_put_off_does_not_read_as_working(box):
    o = _run(box, _MODEL, """
        const at = (status) => M.runWords({ ...GOAL, run: { status } });
        out({ going: at('going'), asking: at('asking'), deferred: at('deferred'), queued: at('queued'),
              done: M.runWords({ ...GOAL, state: 'done', run: { status: 'asking' } }),
              card: M.cardOf({ ...GOAL, run: { status: 'asking' } }).dot });
    """)
    assert o["going"] == "Working" and o["asking"] == "Waiting for your OK"
    assert o["deferred"] == "Waiting for room" and o["queued"] == "In line"
    assert o["done"] == "Done", "only a Working goal borrows its run's words"
    assert o["card"]["words"] == "Waiting for your OK" and o["card"]["cls"] == "apo-dot-working"


def test_tokens_are_shown_on_any_model_and_the_line_never_goes_back_down(box):
    o = _run(box, _MODEL, """
        out({ card: M.cardOf(GOAL).spend, paid: M.cardOf({ ...GOAL, progress: null, spent_tokens: 12000 }).spend,
              team: M.spendLine(GOAL, HANDED, null), live: M.spendLine(GOAL, SOLO, LIVE),
              ended: M.tokensUsed(GOAL, SOLO, { ...LIVE, status: 'none' }),
              floored: M.spendLine(GOAL, SOLO, null, 9300), fresh: M.spendLine({ id: 'x' }, null, null) });
    """)
    assert o["card"] == "9k tokens", "a local model's tokens are on the card, not only what was charged"
    assert o["paid"] == "12k tokens"
    assert o["team"].startswith("13.2k tokens so far. ")
    assert o["live"].startswith("9.3k tokens so far. "), "what the open run has streamed rides on top"
    assert o["ended"] == 9000, "a run that has let go adds nothing: its count is in the team's"
    assert o["floored"].startswith("9.3k tokens so far. ")
    assert o["fresh"].startswith("No tokens yet. ")


def test_a_goals_card_shows_its_teams_tokens_where_the_server_says_them(box):
    o = _run(box, _MODEL, """
        out({ team: M.cardOf({ ...GOAL, team_tokens: 13200 }).spend, own: M.cardOf(GOAL).spend,
              paid: M.cardOf({ ...GOAL, progress: null, spent_tokens: 500 }).spend, none: M.cardOf({ id: 'x' }).spend });
    """)
    assert o == {"team": "13.2k tokens", "own": "9k tokens", "paid": "500 tokens", "none": ""}


def test_a_runs_steps_read_in_plain_words_and_the_board_follows_who_works(box):
    o = _run(box, _MODEL, """
        const l = M.liveNow(LIVE);
        out({ steps: l.steps.map((s) => [s.tool, s.detail, s.status]), saying: l.saying, words: l.words,
              asking: M.liveNow({ status: 'asking', words: 'Waiting for your OK to run bash.' }),
              none: M.liveNow(null), solo: M.followed(SOLO), handed: M.followed(HANDED),
              idle: M.followed({ members: [{ id: 'g1', state: 'done' }] }),
              fleet: ['roster', 'ask', 'escalate', 'nope'].map((a) => M.stepWords('fleet', `{"action": "${a}"}`).detail) });
    """)
    assert o["steps"] == [["plan", "Updated its plan", "ok"], ["team", "Handed part of it on", "ok"],
                          ["bash", "sudo apt-get update", "running"]]
    assert o["saying"] == "Refreshing the lists now." and o["words"] == "Working"
    assert o["asking"]["note"] == "Waiting for your OK to run bash." and o["asking"]["words"] == "Waiting for your OK"
    assert o["none"]["status"] == "none" and o["none"]["steps"] == []
    assert o["solo"] == {"id": "g1", "owner": "Ops lead"}
    assert o["handed"] == {"id": "c1", "owner": "Workstation operator"}, "the teammate handed the work last"
    assert o["idle"] is None
    assert o["fleet"] == ["Looked at who could help", "Asked a teammate", "Raised it to you", "Worked with its team"]


def test_an_approval_says_who_asks_to_do_what_and_shows_the_exact_thing(box):
    o = _run(box, _MODEL, """
        out({ bash: M.approvalWords({ tool: 'bash', lead: 'Ops lead', detail: 'rm -rf ~/old', why: 'It deletes files.' }),
              other: M.approvalWords({ tool: 'manage_calendar' }) });
    """)
    assert o["bash"] == {"ask": "Ops lead wants your OK to run this command.", "detail": "rm -rf ~/old",
                         "why": "It deletes files."}
    assert o["other"]["ask"] == "The lead wants your OK to use manage_calendar."


# ── the board ──────────────────────────────────────────────────────────────

def test_the_board_ticks_the_leads_plan_and_shows_its_run_and_its_tokens(box):
    o = _run(box, _PREAMBLE, """
        server.tasks = [GOAL]; server.team = SOLO; server.live = { g1: LIVE };
        D.mountDeck();
        await D.openGoal('g1');
        await settle();
        const plan = section('Plan');
        const now = section('On it now');
        const o = {
          head: texts(board(), '.apo-board-meta'),
          planTitle: plan.querySelector('.apo-deck-sec-t').textContent,
          ticks: plan.querySelectorAll('.apo-tick').map((li) => [li.querySelector('.apo-tick-t').textContent,
                                                                 li.className.includes('is-done'), li.getAttribute('aria-label')]),
          team: section('Team').textContent,
          now: texts(now, '.apo-card-line'), say: texts(now, '.apo-live-say'),
          steps: now.querySelectorAll('.apo-live-step').map((li) => [li.className, li.textContent]),
          stop: !!button(board(), 'Stop'), again: !!button(board(), 'Run again'), done: !!button(board(), 'Mark done'),
          rail: document.getElementById('apollo-control').querySelector('.apo-goal-meta').textContent,
          asked: log.calls.filter((c) => c.url.endsWith('/run')).map((c) => c.url),
        };
        D.unmountDeck();
        out(o);
    """)
    assert o["head"][0] == "Working · Led by Ops lead"
    assert o["head"][1].startswith("9.3k tokens so far. "), o["head"]
    assert o["planTitle"] == "Plan · 2 of 3 done"
    assert o["ticks"] == [
        ["Refresh the package lists with apt", True, "Done: Refresh the package lists with apt"],
        ["Install Docker from the Ubuntu archive", True, "Done: Install Docker from the Ubuntu archive"],
        ["Check docker --version and report", False, "To do: Check docker --version and report"]]
    # The goal is the board's heading: a lead working alone is not listed under it again.
    assert o["team"] == "TeamThe lead hasn't handed any part of this on yet."
    assert o["now"] == ["Ops lead is on it."] and o["say"] == ["Refreshing the lists now."]
    assert [s[1] for s in o["steps"]] == ["planUpdated its plan", "teamHanded part of it on",
                                          "bashsudo apt-get updaterunning"]
    assert "apo-live-running" in o["steps"][2][0] and "apo-live-ok" in o["steps"][0][0]
    assert o["stop"] is True and o["again"] is False and o["done"] is False
    assert o["rail"] == "Working · Led by Ops lead · 9k tokens"
    assert o["asked"] == ["/api/apollo/tasks/g1/run"]


def test_the_board_follows_the_teammate_the_work_was_handed_to(box):
    o = _run(box, _PREAMBLE, """
        server.tasks = [{ ...GOAL, state: 'waiting', next_step: 'Waiting on Workstation operator.', run: { status: 'none' } }];
        server.team = HANDED;
        server.live = { c1: { ...LIVE, saying: '', steps: [{ tool: 'bash', detail: 'sudo apt-get update', status: 'running' }] } };
        D.mountDeck();
        await D.openGoal('g1');
        await settle();
        const now = section('On it now');
        const o = {
          head: texts(board(), '.apo-board-meta')[0],
          team: section('Team').querySelectorAll('.apo-step').map((li) => li.textContent),
          now: texts(now, '.apo-card-line'), steps: texts(now, '.apo-live-step'),
          label: now.querySelector('.apo-live-steps').getAttribute('aria-label'),
          stop: !!button(board(), 'Stop'), again: !!button(board(), 'Run again'),
          moves: texts(board(), '.apo-move'),
          asked: log.calls.filter((c) => c.url.endsWith('/run')).map((c) => c.url),
        };
        D.unmountDeck();
        out(o);
    """)
    assert o["head"] == "Waiting · Led by Ops lead"
    # Each row ends with its Talk button (`test_apollos_board_lets_you_talk_to_each_worker_js`).
    assert o["team"] == ["Install DockerOps lead · Leads the goal · Waiting · 2 of 3 doneTalk",
                         "Run apt and install docker.ioWorkstation operator · Delegate · Working · 1 of 2 doneTalk"]
    assert o["now"] == ["Workstation operator: Run apt and install docker.io"]
    assert o["steps"] == ["bashsudo apt-get updaterunning"]
    assert o["label"] == "What Workstation operator just did"
    # Someone under the goal is working: Stop reaches it, and Run again would start the lead beside it.
    assert o["stop"] is True and o["again"] is False
    assert o["moves"] == ["Ops lead handed Workstation operator: Run apt and install docker.io"]
    assert o["asked"] == ["/api/apollo/tasks/c1/run"], "the run read is the working teammate's, not the waiting lead's"


def test_the_run_is_read_between_polls_and_only_its_part_of_the_board_moves(box):
    o = _run(box, _PREAMBLE, """
        server.tasks = [GOAL]; server.team = SOLO; server.live = { g1: LIVE };
        D.mountDeck();
        await D.openGoal('g1');
        await settle();
        const plan = section('Plan');
        const tick = plan.querySelector('.apo-tick');
        const chat = board().querySelector('.tc-stub');
        const teamReads = () => log.calls.filter((c) => c.url.endsWith('/team')).length;
        const before = { spend: texts(board(), '.apo-board-meta')[1], teams: teamReads() };
        server.live = { g1: { ...LIVE, streamed_tokens: 1300, saying: 'Installing Docker now.',
                              steps: [...LIVE.steps, { tool: 'bash', detail: 'docker --version', status: 'running' }] } };
        await wait(1700);
        const mid = { spend: texts(board(), '.apo-board-meta')[1], say: texts(board(), '.apo-live-say'),
                      last: texts(board(), '.apo-live-step').slice(-1), teams: teamReads(),
                      sameTick: plan.querySelector('.apo-tick') === tick, sameChat: board().querySelector('.tc-stub') === chat };
        // The run lets go: the count the team now holds is lower than what was streamed on screen for a moment.
        server.live = { g1: { status: 'none', steps: [] } };
        server.tasks = [{ ...GOAL, state: 'done', outcome: 'Docker is installed.', run: { status: 'none' },
                          progress: { ...GOAL.progress, plan: PLAN.map((s) => ({ ...s, done: true })), plan_done: 3 } }];
        server.team = { ...SOLO, tokens: 9800, members: [{ ...SOLO.members[0], state: 'done' }] };
        await wait(1700);
        await settle();
        const after = { spend: texts(board(), '.apo-board-meta')[1], head: texts(board(), '.apo-board-meta')[0],
                        planTitle: section('Plan').querySelector('.apo-deck-sec-t').textContent,
                        outcome: section('Outcome').textContent, now: section('On it now').textContent,
                        team: section('Team').textContent,
                        stop: !!button(board(), 'Stop'), again: !!button(board(), 'Run again') };
        const runsRead = log.calls.filter((c) => c.url.endsWith('/run')).length;
        await wait(1700);
        const quiet = log.calls.filter((c) => c.url.endsWith('/run')).length === runsRead;
        D.unmountDeck();
        out({ before, mid, after, quiet });
    """)
    assert o["before"]["spend"].startswith("9.3k tokens so far. ")
    assert o["mid"]["spend"].startswith("10.3k tokens so far. "), "the count moves with the run, between polls"
    assert o["mid"]["say"] == ["Installing Docker now."] and o["mid"]["last"] == ["bashdocker --versionrunning"]
    assert o["mid"]["teams"] == o["before"]["teams"], "reading the run does not read the whole board again"
    assert o["mid"]["sameTick"] is True and o["mid"]["sameChat"] is True, "the plan and the lead's chat were not rebuilt"
    # The run ended: the board caught up at once, without waiting for the next poll.
    assert o["after"]["head"] == "Done · Led by Ops lead"
    assert o["after"]["planTitle"] == "Plan · 3 of 3 done"
    assert o["after"]["outcome"] == "OutcomeDocker is installed."
    assert o["after"]["now"] == "On it nowNobody is running on this right now."
    assert o["after"]["team"] == "TeamThe lead did this itself."
    assert o["after"]["spend"].startswith("10.3k tokens so far. "), "tokens used never read lower than they did"
    # A done goal offers neither: the server refuses to run a done goal again
    # ("That task is done. Start a new one to do more."), so the button only refused.
    assert o["after"]["stop"] is False and o["after"]["again"] is False
    assert o["quiet"] is True, "nothing is working, so nothing is read between polls"


def test_stop_reaches_the_goal_and_mark_done_takes_an_asking_goal_as_done(box):
    o = _run(box, _PREAMBLE, """
        server.tasks = [GOAL]; server.team = SOLO; server.live = { g1: LIVE };
        D.mountDeck();
        await D.openGoal('g1');
        await settle();
        button(board(), 'Stop').click();
        await settle();
        const ASKING = { ...GOAL, state: 'needs_you', run: { status: 'none' }, next_step: 'Docker 29.1.3 is installed.',
                         question: 'Ops lead answered without writing a plan or using a tool. Take that as done, or run it again?' };
        server.tasks = [ASKING];
        server.team = { ...SOLO, members: [{ ...SOLO.members[0], state: 'needs_you' }] };
        server.live = {};
        await D.refresh();
        await settle();
        const acts = board().querySelector('.apo-board-h').querySelectorAll('.apo-btn').map((b) => b.textContent);
        const ask = section('Needs your answer').querySelector('.apo-q').textContent;
        // The lead says more before the person presses: Mark done keeps its latest words.
        server.tasks = [{ ...ASKING, next_step: 'Docker 29.1.3 is installed and running.' }];
        await D.refresh();
        await settle();
        button(board(), 'Mark done').click();
        await settle();
        const writes = log.calls.filter((c) => c.method !== 'GET').map((c) => [c.method, c.url, c.body]);
        D.unmountDeck();
        out({ acts, ask, writes, toasts: log.toasts });
    """)
    assert o["acts"] == ["Run again", "Mark done"]
    assert o["ask"].startswith("Ops lead answered without writing a plan")
    assert o["writes"] == [
        ["POST", "/api/apollo/tasks/g1/stop", None],
        ["PATCH", "/api/apollo/tasks/g1", {"state": "done", "outcome": "Docker 29.1.3 is installed and running."}]]
    assert o["toasts"] == ["Stopped. Nothing more runs on it until you say.", "Marked done."]


def test_a_goal_waiting_on_a_card_says_so_and_the_card_shows_the_command(box):
    o = _run(box, _PREAMBLE, """
        server.tasks = [{ ...GOAL, run: { status: 'asking' }, progress: { ...GOAL.progress, note: 'Waiting for your OK.' } }];
        server.team = SOLO;
        server.live = { g1: { ...LIVE, status: 'asking', words: 'Waiting for your OK to run bash.', saying: '' } };
        server.approvals = [{ task_id: 'g1', title: 'Install Docker', lead: 'Ops lead', run_task_id: 'rt1', run_id: 'r1',
                              approval_id: 'ap1', tool: 'bash', question: 'Run it?', why: 'It deletes files.',
                              detail: 'rm -rf ~/old-docker' }];
        D.mountDeck();
        await D.openGoal('g1');
        await settle();
        const card = needs().querySelector('.apo-need');
        const o = {
          head: texts(board(), '.apo-board-meta'),
          rail: document.getElementById('apollo-control').querySelector('.apo-goal-meta').textContent,
          note: texts(section('On it now'), '.apo-live-note'),
          ask: card.querySelector('.apo-q').textContent, what: card.querySelector('.apo-need-what').textContent,
          why: texts(card, '.apo-card-line'),
          labels: card.querySelectorAll('.apo-btn').map((b) => b.getAttribute('aria-label')).filter(Boolean),
        };
        button(card, 'Allow once').click();
        await settle();
        o.posts = log.calls.filter((c) => c.method === 'POST').map((c) => [c.url, c.body]);
        D.unmountDeck();
        out(o);
    """)
    assert o["head"][0] == "Waiting for your OK · Led by Ops lead"
    assert len(o["head"]) == 2 and o["head"][1].startswith("9.3k tokens so far. "), "said once, not again as a note"
    assert o["rail"].startswith("Waiting for your OK · Led by Ops lead")
    assert o["note"] == ["Waiting for your OK to run bash."]
    assert o["ask"] == "Ops lead wants your OK to run this command."
    assert o["what"] == "rm -rf ~/old-docker" and o["why"] == ["It deletes files."]
    assert o["labels"] == ["Allow once: bash", "Deny: bash"]
    assert o["posts"] == [["/api/tasks/rt1/runs/r1/answer", {"approval_id": "ap1", "decision": "approve_task"}]]


def test_a_poll_never_wipes_an_answer_being_typed(box):
    o = _run(box, _PREAMBLE, """
        const ASK = { ...GOAL, state: 'needs_you', run: { status: 'none' }, question: 'Which channel?', next_step: null };
        server.tasks = [ASK];
        server.team = { ...SOLO, members: [{ ...SOLO.members[0], state: 'needs_you' }] };
        D.mountDeck();
        await D.openGoal('g1');
        await settle();
        const onBoard = section('Needs your answer').querySelector('.apo-input');
        onBoard.value = 'The stable one';
        const side = needs().querySelector('.apo-input');
        side.value = 'Stable';
        document.activeElement = side;
        // Tokens move and another goal asks: the board's parts and Needs you both redraw.
        server.tasks = [{ ...ASK, progress: { ...ASK.progress, tokens: 9900 } },
                        { ...ASK, id: 'g2', title: 'Pick a date', question: 'Friday or Monday?' }];
        server.team = { ...server.team, tokens: 9900 };
        await D.refresh();
        await settle();
        const rows = needs().querySelectorAll('.apo-need');
        const kept = rows.find((r) => r.dataset.taskId === 'g1').querySelector('.apo-input');
        const o = {
          rows: rows.map((r) => r.dataset.taskId),
          boardKept: section('Needs your answer').querySelector('.apo-input') === onBoard && onBoard.value,
          sideKept: kept.value, sideFocused: !!kept.focused,
          other: rows.find((r) => r.dataset.taskId === 'g2').querySelector('.apo-input').value,
          spend: texts(board(), '.apo-board-meta')[1],
        };
        D.unmountDeck();
        out(o);
    """)
    assert sorted(o["rows"]) == ["g1", "g2"]
    assert o["boardKept"] == "The stable one", "the board's own answer box is the same node, with its words"
    assert o["sideKept"] == "Stable" and o["sideFocused"] is True and o["other"] == ""
    assert o["spend"].startswith("9.9k tokens so far. ")


def test_start_it_says_on_it_only_when_a_run_started(box):
    """The form's toast said "On it" whatever came back (audit row 4.10), also
    for a goal whose lead could not be started and so came back asking."""
    o = _run(box, _PREAMBLE, """
        const start = async (made) => {
          server.made = made;
          server.tasks = [made];
          server.team = { ...SOLO, members: [{ ...SOLO.members[0], state: made.state }] };
          const form = document.getElementById('apollo-deck').querySelector('.apo-newgoal');
          form.querySelectorAll('.apo-input')[0].value = made.title;
          form.dispatchEvent({ type: 'submit', preventDefault() {} });
          await settle();
          return log.toasts.pop();
        };
        D.mountDeck();
        await settle();
        const going = await start({ ...GOAL });
        const refused = await start({ ...GOAL, id: 'g2', state: 'needs_you', started: false, run: { status: 'none' },
                                      question: 'Agents are paused by your admin. Start it again once they are back.' });
        const bare = await start({ ...GOAL, id: 'g3', state: 'needs_you', started: false, run: { status: 'none' },
                                   question: null, next_step: null });
        D.unmountDeck();
        out({ going, refused, bare });
    """)
    assert o["going"] == "On it. Ops lead is leading it."
    assert o["refused"] == "Agents are paused by your admin. Start it again once they are back."
    assert o["bare"] == "Made, but it has not started."


def test_a_second_press_sends_nothing_while_the_first_is_on_its_way(box):
    """Run again stayed live while its request was on its way: a double press
    started two runs of the same lead, and Stop then reached one of them."""
    o = _run(box, _PREAMBLE, """
        const ASKING = { ...GOAL, state: 'needs_you', run: { status: 'none' }, question: 'You stopped it. Run it again?' };
        server.tasks = [ASKING];
        server.team = { ...SOLO, members: [{ ...SOLO.members[0], state: 'needs_you' }] };
        D.mountDeck();
        await D.openGoal('g1');
        await settle();
        const again = button(board(), 'Run again');
        again.click();
        const during = { disabled: again.disabled, busy: again.getAttribute('aria-busy'), words: again.textContent };
        again.click();
        again.click();
        await settle();
        const after = { disabled: again.disabled, busy: again.getAttribute('aria-busy'), words: again.textContent };

        // Stop, the same.
        server.tasks = [GOAL]; server.team = SOLO; server.live = { g1: LIVE };
        await D.refresh();
        await settle();
        const stop = button(board(), 'Stop');
        stop.click();
        const stopping = stop.textContent;
        stop.click();
        await settle();

        // One answer per card: Allow, then Deny before the first has landed.
        server.approvals = [{ task_id: 'g1', title: 'Install Docker', lead: 'Ops lead', run_task_id: 'rt1', run_id: 'r1',
                              approval_id: 'ap1', tool: 'bash', question: 'allow bash?', why: '', detail: 'rm -rf ~/old' }];
        await D.refresh();
        await settle();
        const allow = button(needs(), 'Allow once');
        const deny = button(needs(), 'Deny');
        allow.click();
        const held = [allow.disabled, deny.disabled];
        deny.click();
        await settle();
        const writes = log.calls.filter((c) => c.method !== 'GET').map((c) => [c.method, c.url, c.body || null]);
        D.unmountDeck();
        out({ during, after, stopping, held, writes });
    """)
    assert o["during"] == {"disabled": True, "busy": "true", "words": "Starting…"}
    assert o["after"] == {"disabled": False, "busy": "false", "words": "Run again"}
    assert o["stopping"] == "Stopping…"
    assert o["held"] == [True, True]
    assert o["writes"] == [
        ["POST", "/api/apollo/tasks/g1/start", None],
        ["POST", "/api/apollo/tasks/g1/stop", None],
        ["POST", "/api/tasks/rt1/runs/r1/answer", {"approval_id": "ap1", "decision": "approve_task"}]]


def test_one_failed_read_leaves_the_open_goal_and_its_chat_where_they_are(box):
    """Any failed read of the open goal's team was taken as "the goal went":
    the board went home and the lead chat was thrown away with what was typed
    in it. A dropped connection or a 5xx is not a goal that is gone."""
    o = _run(box, _PREAMBLE, """
        server.tasks = [GOAL]; server.team = SOLO; server.live = { g1: LIVE };
        const real = globalThis.fetch;
        let fail = 0;
        globalThis.fetch = async (url, opts) => {
          if (fail && url.endsWith('/team')) {
            if (fail === 'down') throw new TypeError('Failed to fetch');
            return { ok: false, status: fail, json: async () => ({ detail: fail === 404 ? 'Not found.' : 'Oops.' }) };
          }
          return real(url, opts);
        };
        D.mountDeck();
        await D.openGoal('g1');
        await settle();
        const deck = document.getElementById('apollo-deck');
        const status = () => deck.querySelector('.apo-deck-status').textContent;
        const shown = () => ({ goal: !!board().querySelector('.apo-board-h'), chat: !!board().querySelector('.tc-stub'),
                               status: status() });
        const chat = board().querySelector('.tc-stub');
        fail = 500;
        await D.refresh(); await settle();
        const after500 = shown();
        fail = 'down';
        await D.refresh(); await settle();
        const afterDrop = shown();
        const sameChat = board().querySelector('.tc-stub') === chat;
        fail = 0;
        await D.refresh(); await settle();
        const back = shown();
        fail = 404;
        await D.refresh(); await settle();
        const gone = shown();
        D.unmountDeck();
        out({ after500, afterDrop, sameChat, back, gone });
    """)
    assert o["after500"] == {"goal": True, "chat": True, "status": "Oops."}
    assert o["afterDrop"] == {"goal": True, "chat": True, "status": "Apollo could not be reached."}
    assert o["sameChat"] is True, "the lead chat, and what was typed in it, is the same one"
    assert o["back"] == {"goal": True, "chat": True, "status": ""}
    assert o["gone"]["goal"] is False and o["gone"]["chat"] is False, "a goal that is gone still goes home"


def test_a_goal_whose_first_read_fails_does_not_sit_over_another_goals_board(box):
    """Keeping the board through a read that failed once is for the goal the
    board already shows. A goal just pressed has no board yet: the one on the
    page is the goal that was open before, with its Stop, Mark done and lead
    chat live, while the rail marked the new goal as the open one. That
    press goes home, as every failed read did before, and says why."""
    o = _run(box, _PREAMBLE, """
        const G2 = { ...GOAL, id: 'g2', title: 'Write the report', hire_id: 'h2' };
        const TEAM2 = { ...SOLO, goal_id: 'g2', members: [{ ...SOLO.members[0], id: 'g2', title: 'Write the report' }] };
        server.tasks = [GOAL, G2]; server.live = { g1: LIVE };
        const real = globalThis.fetch;
        let fail = false;
        globalThis.fetch = async (url, opts) => {
          if (url.endsWith('/g1/team')) return { ok: true, status: 200, json: async () => SOLO };
          if (url.endsWith('/g2/team')) {
            if (fail) return { ok: false, status: 502, json: async () => ({ detail: 'Bad gateway.' }) };
            return { ok: true, status: 200, json: async () => TEAM2 };
          }
          return real(url, opts);
        };
        D.mountDeck();
        await D.openGoal('g1');
        await settle();
        const open = () => document.querySelectorAll('.apo-goal').filter((c) => c.classList.contains('is-open'))
          .map((c) => c.dataset.taskId);
        const head = () => { const h = board().querySelector('.apo-board-h'); return h ? h.textContent : null; };
        const first = { open: open(), head: head() };
        fail = true;
        log.toasts.length = 0;
        await D.openGoal('g2');
        await settle();
        const failed = { open: open(), head: head(), goal: D.openGoalId(), stop: !!button(board(), 'Stop'),
                         chat: !!board().querySelector('.tc-stub'), toasts: log.toasts.slice() };
        fail = false;
        await D.openGoal('g2');
        await settle();
        const later = { open: open(), head: head() };
        D.unmountDeck();
        out({ first, failed, later });
    """)
    assert o["first"]["open"] == ["g1"] and "Install Docker" in o["first"]["head"]
    failed = o["failed"]
    assert failed["head"] is None and not failed["stop"] and not failed["chat"], \
        "the board of the goal that was open before is not left under the new one's name"
    assert failed["open"] == [] and failed["goal"] is None, "home, as before"
    assert failed["toasts"] == ["Bad gateway."], "and the press says why"
    assert o["later"]["open"] == ["g2"] and "Write the report" in o["later"]["head"], "it opens once it reads"


def test_what_moves_every_second_is_not_read_out_over_everything_else(box):
    """The board is a live region. *On it now* and the token line are redrawn
    every 1.5 seconds while a run streams, and each redraw was queued for a
    screen reader: nothing else on the page could be heard during a run."""
    o = _run(box, _PREAMBLE, """
        server.tasks = [GOAL]; server.team = SOLO; server.live = { g1: LIVE };
        D.mountDeck();
        await D.openGoal('g1');
        await settle();
        const live = (el) => el.getAttribute('aria-live');
        const res = { board: live(board()), spend: live(board().querySelector('.apo-board-spend')),
                      now: live(section('On it now').querySelector('.apo-deck-sec-b')),
                      plan: live(section('Plan').querySelector('.apo-deck-sec-b')) };
        D.unmountDeck();
        out(res);
    """)
    assert o == {"board": "polite", "spend": "off", "now": "off", "plan": None}, "a goal that moves is still read out"


def test_a_request_that_never_answers_is_given_up_on_so_the_deck_keeps_polling():
    src = DECK.read_text(encoding="utf-8")
    api = src[src.index("async function _api("):src.index("function _readSeen()")]
    assert "new AbortController()" in api and "setTimeout(() => stop.abort(), API_MS)" in api
    assert "clearTimeout(giveUp)" in api
    assert "Apollo took too long to answer." in api
    loop = src[src.index("function _loop() {"):src.index("/** Put the deck on the page")]
    assert "finally { if (_deck) _loop(); }" in loop, "the next poll is set only once this one ends, so it must end"


def test_a_goal_that_asks_says_why_on_the_board_and_under_needs_you(box):
    """The owner's Keystone test (2026-12-05): Needs you is only ever for
    information or his authority, flagged potentially destructive or a design
    shift, and the flag shows wherever the question does."""
    o = _run(box, _PREAMBLE, """
        const ASK = { ...GOAL, state: 'needs_you', run: { status: 'none' }, next_step: null,
                      question: 'Delete the old keystone-inc folder and start clean?',
                      ask_kind: 'destructive', ask_words: 'Potentially destructive' };
        server.tasks = [ASK, { ...ASK, id: 'g2', title: 'Pick a host', question: 'Netlify or Pages?',
                               ask_kind: null, ask_words: null }];
        server.team = { ...SOLO, members: [{ ...SOLO.members[0], state: 'needs_you' }] };
        D.mountDeck();
        await D.openGoal('g1');
        await settle();
        const rows = needs().querySelectorAll('.apo-need');
        const flag = (el) => { const f = el.querySelector('.apo-ask-kind'); return f ? [f.textContent, f.className] : null; };
        const o = {
          board: flag(section('Needs your answer')),
          side: flag(rows.find((r) => r.dataset.taskId === 'g1')),
          plain: flag(rows.find((r) => r.dataset.taskId === 'g2')),
        };
        D.unmountDeck();
        out(o);
    """)
    assert o["board"] == ["Potentially destructive", "apo-ask-kind apo-ask-destructive"]
    assert o["side"] == ["Potentially destructive", "apo-ask-kind apo-ask-destructive"]
    assert o["plain"] is None, "a question with no reason on it draws no flag"


def test_working_poll_before_the_revision_reply_does_not_lock_the_next_revision(box):
    o = _run(box, _PREAMBLE, """
        const done = { ...GOAL, state: 'done', done_at: GOAL.updated_at, outcome: 'Reviewed.',
                       run: { status: 'ended' } };
        const team = { ...SOLO, members: [{ ...SOLO.members[0], state: 'done' }] };
        server.tasks = [done]; server.team = team;
        D.mountDeck();
        await D.openGoal('g1');
        await settle();
        const fetch = globalThis.fetch;
        let finish, posted;
        globalThis.fetch = async (url, opts) => {
          if (!url.endsWith('/start')) return fetch(url, opts);
          posted = JSON.parse(opts.body);
          return new Promise(resolve => { finish = () => resolve({ ok: true, json: async () => ({...GOAL, started: true}) }); });
        };
        button(board(), 'Request a revision').click();
        const form = board().querySelector('.apo-revision');
        form.querySelector('.apo-input').value = 'Add a comparison.';
        form.dispatchEvent({type: 'submit', preventDefault() {}});
        await settle();
        server.tasks = [GOAL]; server.team = SOLO; server.live = { g1: LIVE };
        await D.refresh();
        const detached = !board().querySelector('.apo-revision');
        finish();
        await settle();
        server.tasks = [{ ...done, outcome: 'Compared.', updated_at: '2026-11-25T10:15:00Z' }];
        server.team = team;
        await D.refresh();
        button(board(), 'Request a revision').click();
        const next = board().querySelector('.apo-revision');
        out({ posted, detached, opened: !next.hidden, draft: next.querySelector('.apo-input').value,
              ready: !button(next, 'Start revision').disabled && !next.querySelector('.apo-input').readOnly });
        D.unmountDeck();
    """)
    assert o == {"posted": {"revision": "Add a comparison.", "expected_updated_at": "2026-11-25T09:10:00Z"},
                 "detached": True, "opened": True, "draft": "", "ready": True}
