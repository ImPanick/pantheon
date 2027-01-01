# SPDX-License-Identifier: AGPL-3.0-or-later
"""Apollo's deck shows the work: goals, the plan, who is on it, what needs you.

The owner's verdict on the first cut (2026-11-24): Apollo was "another
ordinary chat ... no tells that it spawned another agent, there's no planning,
delegation, nothing". The shape he chose: a goals rail, a live board of the
open goal (its plan with an owner per step, who is running now, the handoffs),
Needs you answered in place, and home.

Driven under node: the deck model (`apolloDeckModel.js`) on its own, then the
deck (`apolloDeck.js`) against a stubbed server. New goal posts a goal that the
server staffs and starts, then opens its board; the board shows each step with
its owner and the handoffs between agents in their names; Needs you answers a
question and an approval in place; leaving takes the deck and the lead's chat
off the page.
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

_GOALS = r"""
export const GOAL = { id: 'g1', title: 'Ship the re-theme', state: 'working', lead_agent: 'a-dev', lead_name: 'Forge',
  next_step: 'Forge is fixing the contrast check.', spent_tokens: 12000, budget_limit: null, hire_id: 'h1',
  updated_at: '2026-11-24T09:10:00Z', created_at: '2026-11-24T08:00:00Z' };
export const ASK = { id: 'g2', title: 'Pick a launch date', state: 'needs_you', lead_agent: 'a-pm', lead_name: 'Compass',
  question: 'Friday or Monday?', updated_at: '2026-11-24T09:05:00Z', created_at: '2026-11-24T07:00:00Z' };
export const DONE = { id: 'g3', title: 'Write the README', state: 'done', lead_agent: null, lead_name: 'Apollo',
  outcome: 'README rewritten.', updated_at: '2026-11-23T20:00:00Z', created_at: '2026-11-23T10:00:00Z' };
export const CHILD = { id: 'c1', title: 'Fix contrast', state: 'working', parent_id: 'g1', lead_agent: 'a-css',
  lead_name: 'Prism', updated_at: '2026-11-24T09:11:00Z' };
export const TEAM = {
  goal_id: 'g1',
  members: [
    { id: 'g1', title: 'Ship the re-theme', state: 'working', parent_id: null, lead: 'a-dev', lead_name: 'Forge', depth: 0 },
    { id: 'c1', title: 'Fix contrast', state: 'working', parent_id: 'g1', lead: 'a-css', lead_name: 'Prism', via: 'delegate', depth: 1 },
    { id: 'c2', title: 'Review the theme', state: 'waiting', parent_id: 'g1', lead: 'a-rev', lead_name: 'Lens', via: 'review', depth: 1 },
  ],
  messages: [
    { id: 'm1', kind: 'delegate', task_id: 'g1', child_id: 'c1', from: 'a-dev', to: 'a-css', body: 'Fix the contrast check', at: '2026-11-24T09:00:00Z' },
    { id: 'm2', kind: 'review', task_id: 'g1', child_id: 'c2', from: 'a-dev', to: 'a-rev', body: 'Check the theme', at: '2026-11-24T09:02:00Z' },
  ],
};
"""

_SHIM = _GOALS + r"""
import { installDom } from './dom.js';
export const document = installDom();
export const log = { calls: [], toasts: [], chats: [], destroyed: [] };
export const server = { tasks: [], approvals: [], created: null };
export const space = { id: 'sp-work' };
globalThis.fetch = async (url, opts = {}) => {
  const method = opts.method || 'GET';
  const body = opts.body ? JSON.parse(opts.body) : undefined;
  log.calls.push({ method, url, body });
  let out = {};
  if (method === 'POST' && url === '/api/apollo/tasks') {
    out = server.created;
    server.tasks = [out, ...server.tasks];
  } else if (url.startsWith('/api/apollo/tasks?')) out = { tasks: server.tasks };
  else if (url.startsWith('/api/apollo/approvals')) out = { approvals: server.approvals };
  else if (url.endsWith('/team')) out = TEAM;
  else if (url.endsWith('/answer')) out = { started: true };
  else if (url.startsWith('/api/apollo/tasks/')) out = server.tasks.find((t) => url.endsWith(t.id)) || {};
  return { ok: true, status: 200, json: async () => out };
};
export function settle(n = 20) {
  let p = Promise.resolve();
  for (let i = 0; i < n; i++) p = p.then(() => new Promise((r) => setTimeout(r, 0)));
  return p;
}
export function page() {
  const cc = document.createElement('main'); cc.id = 'chat-container';
  const top = document.createElement('div'); top.className = 'chat-top-bar';
  const hist = document.createElement('div'); hist.id = 'chat-history';
  cc.appendChild(top); cc.appendChild(hist);
  document.body.appendChild(cc);
  return { cc, top, hist };
}
export const texts = (root, cls) => root.querySelectorAll(cls).map((n) => n.textContent);
"""

_STUBS = {
    "ui.js": "import { log } from './shim.js';\nexport default { showToast: (m) => log.toasts.push(m) };\n",
    "apolloSpaces.js": (
        "import { space } from './shim.js';\n"
        "export function currentSpace() { return space.id; }\n"
        "export function spaceParam() { return space.id || 'top'; }\n"
        "export function onSpaceChange(fn) { space.fn = fn; return () => { space.fn = null; }; }\n"
    ),
    "apolloTaskChat.js": (
        "import { document, log } from './shim.js';\n"
        "export function createTaskChat(id) {\n"
        "  log.chats.push(id);\n"
        "  const el = document.createElement('section'); el.className = 'tc-stub'; el.textContent = `chat with ${id}`;\n"
        "  return { el, taskId: String(id), destroy() { log.destroyed.push(id); el.remove(); } };\n"
        "}\n"
        "export function popOutTaskChat() {}\n"
    ),
}

_PREAMBLE = (
    "import { document, log, server, space, settle, page, texts, GOAL, ASK, DONE, CHILD, TEAM } from './shim.js';\n"
    "const D = await import('./apolloDeck.js');\n"
    "const out = (o) => console.log(JSON.stringify(o));\n"
    "const P = page();\n"
)


@pytest.fixture(scope="module")
def box(tmp_path_factory):
    return _make_sandbox(tmp_path_factory.mktemp("apollodeck"), DECK, _SHIM, _STUBS)


# ── the model ──────────────────────────────────────────────────────────────

def test_the_rail_puts_what_needs_you_first_and_hides_delegates(box):
    o = _run(box, "import { GOAL, ASK, DONE, CHILD, TEAM } from './shim.js';\n"
                  "const M = await import('./apolloDeckModel.js');\n"
                  "const out = (o) => console.log(JSON.stringify(o));\n", """
        const r = M.railRows([DONE, GOAL, CHILD, ASK]);
        out({ open: r.open.map((t) => t.id), done: r.done.map((t) => t.id),
              card: M.cardOf(GOAL), ask: M.cardOf(ASK).line });
    """)
    assert o["open"] == ["g2", "g1"] and o["done"] == ["g3"]
    assert o["card"]["lead"] == "Led by Forge" and o["card"]["spend"] == "12k tokens"
    assert o["card"]["line"] == "Forge is fixing the contrast check."
    assert o["ask"] == "Friday or Monday?"


def test_the_plan_has_an_owner_per_step_and_the_handoffs_name_the_agents(box):
    o = _run(box, "import { TEAM, GOAL, ASK } from './shim.js';\n"
                  "const M = await import('./apolloDeckModel.js');\n"
                  "const out = (o) => console.log(JSON.stringify(o));\n", """
        out({ steps: M.planSteps(TEAM).map((s) => [s.title, s.owner, s.role, s.depth]),
              moves: M.handoffs(TEAM).map((m) => m.line),
              now: M.runningNow(TEAM),
              home: M.home([GOAL, ASK], [{ approval_id: 'x' }], '2026-11-24T09:06:00Z') });
    """)
    assert o["steps"] == [["Ship the re-theme", "Forge", "Leads the goal", 0],
                          ["Fix contrast", "Prism", "Delegate", 1],
                          ["Review the theme", "Lens", "Reviewing", 1]]
    assert o["moves"] == ["Forge handed Prism: Fix the contrast check",
                          "Forge sent for review to Lens: Check the theme"]
    assert o["now"] == [{"owner": "Forge", "on": "Ship the re-theme"}, {"owner": "Prism", "on": "Fix contrast"}]
    assert o["home"]["headline"] == "2 things need you"
    assert [m["id"] for m in o["home"]["moved"]] == ["g1"]
    assert o["home"]["running"] == [{"id": "g1", "title": "Ship the re-theme", "lead": "Forge"}]


# ── the deck ───────────────────────────────────────────────────────────────

def test_the_deck_mounts_above_the_chat_with_goals_home_and_needs_you(box):
    o = _run(box, _PREAMBLE, """
        server.tasks = [GOAL, ASK, DONE];
        D.mountDeck();
        await settle();
        const deck = document.getElementById('apollo-deck');
        const kids = P.cc.childNodes;
        // The deck, the handle that sets its share of the page, then the thread.
        const between = kids.slice(kids.indexOf(deck) + 1, kids.indexOf(P.hist)).map((n) => n.className);
        const beforeHistory = kids.indexOf(deck) < kids.indexOf(P.hist) && between.join() === 'apo-split';
        const goals = deck.querySelectorAll('.apo-goal').map((b) => [b.dataset.taskId, b.textContent]);
        const board = deck.querySelector('.apo-deck-board').textContent;
        const needs = deck.querySelector('.apo-deck-needs').textContent;
        D.unmountDeck();
        out({ beforeHistory, goals, board, needs,
              gone: !document.getElementById('apollo-deck') && !P.cc.querySelector('.apo-split'), spaceUnhooked: !space.fn });
    """)
    assert o["beforeHistory"] is True
    assert [g[0] for g in o["goals"]] == ["g2", "g1", "g3"]
    assert "Led by Forge" in o["goals"][1][1] and "Led by Compass" in o["goals"][0][1]
    assert "1 thing needs you" in o["board"] and "Ship the re-theme" in o["board"]
    assert "Friday or Monday?" in o["needs"]
    assert o["gone"] is True and o["spaceUnhooked"] is True


def test_new_goal_is_staffed_by_the_server_and_opens_its_board(box):
    o = _run(box, _PREAMBLE, """
        server.tasks = [];
        server.created = GOAL;
        D.mountDeck();
        await settle();
        const deck = document.getElementById('apollo-deck');
        const form = deck.querySelector('.apo-newgoal');
        const [title, brief] = form.querySelectorAll('.apo-input');
        title.value = 'Ship the re-theme';
        brief.value = 'Use the site look';
        form.dispatchEvent({ type: 'submit', preventDefault() {} });
        await settle();
        const posted = log.calls.find((c) => c.method === 'POST');
        const board = deck.querySelector('.apo-deck-board');
        const steps = board.querySelectorAll('.apo-step').map((s) => s.textContent);
        const moves = texts(board, '.apo-move');
        const chatIn = !!board.querySelector('.tc-stub');
        const open = D.openGoalId();
        D.unmountDeck();
        out({ posted, toasts: log.toasts, open, steps, moves, chatIn, chats: log.chats, destroyed: log.destroyed });
    """)
    assert o["posted"] == {"method": "POST", "url": "/api/apollo/tasks",
                           "body": {"title": "Ship the re-theme", "brief": "Use the site look",
                                    "space_id": "sp-work", "start": True}}
    assert o["toasts"] == ["On it. Forge is leading it."]
    assert o["open"] == "g1"
    assert any("Fix contrast" in s and "Prism" in s and "Delegate" in s for s in o["steps"])
    assert any("Review the theme" in s and "Lens" in s and "Reviewing" in s for s in o["steps"])
    assert o["moves"] == ["Forge handed Prism: Fix the contrast check",
                          "Forge sent for review to Lens: Check the theme"]
    assert o["chatIn"] is True and o["chats"] == ["g1"] and o["destroyed"] == ["g1"]


def test_needs_you_answers_a_question_and_an_approval_in_place(box):
    o = _run(box, _PREAMBLE, """
        server.tasks = [ASK];
        server.approvals = [{ task_id: 'g2', title: 'Pick a launch date', run_task_id: 'rt9', run_id: 'r9',
                              approval_id: 'ap1', tool: 'send_email', question: 'Send it?', why: 'Mail goes out' }];
        D.mountDeck();
        await settle();
        const needs = document.getElementById('apollo-deck').querySelector('.apo-deck-needs');
        const count = needs.querySelector('.apo-count').textContent;
        const form = needs.querySelector('.apo-answer');
        form.querySelector('.apo-input').value = 'Friday';
        form.dispatchEvent({ type: 'submit', preventDefault() {} });
        await settle();
        const allow = needs.querySelectorAll('.apo-btn').find((b) => b.textContent === 'Allow once');
        allow.click();
        await settle();
        const posts = log.calls.filter((c) => c.method === 'POST').map((c) => [c.url, c.body]);
        D.unmountDeck();
        out({ count, posts });
    """)
    assert o["count"] == "2"
    assert o["posts"] == [
        ["/api/apollo/tasks/g2/answer", {"answer": "Friday"}],
        ["/api/tasks/rt9/runs/r9/answer", {"approval_id": "ap1", "decision": "approve_task"}],
    ]


def test_a_space_change_takes_the_board_home(box):
    o = _run(box, _PREAMBLE, """
        server.tasks = [GOAL];
        D.mountDeck();
        await settle();
        await D.openGoal('g1');
        await settle();
        const before = D.openGoalId();
        space.id = 'sp-home';
        space.fn();
        await settle();
        const after = D.openGoalId();
        const asked = log.calls.some((c) => c.url === '/api/apollo/tasks?space=sp-home');
        D.unmountDeck();
        out({ before, after, asked });
    """)
    assert o == {"before": "g1", "after": None, "asked": True}


# ── the deck's share of the page ───────────────────────────────────────────
#
# The owner's test, 2026-12-02: "we have a chat mode but then the goals box above
# takes up 90% of the real estate on screen. Can we re-ogranize this better?
# optimize the display of information/cards". The deck is as tall as what it
# holds, up to a share of the page; the board spends width before height; and a
# handle under the deck lets the person set the share.

def test_the_share_is_held_to_what_the_handle_allows(box):
    o = _run(box, "const M = await import('./apolloDeckModel.js');\n"
                  "const out = (o) => console.log(JSON.stringify(o));\n", """
        out({
          auto: M.CAP_AUTO, least: M.CAP_MIN, most: M.CAP_MAX,
          kept: M.clampCap(0.5, 1000), low: M.clampCap(0.02, 1000), high: M.clampCap(0.95, 1000),
          shortColumn: M.clampCap(0.02, 400),
          junk: [M.clampCap('x'), M.clampCap(NaN), M.clampCap(0), M.clampCap(-1)],
          read: [M.readCap('0.52'), M.readCap(null), M.readCap(''), M.readCap('banana'), M.readCap('0.95'), M.readCap('0.01'), M.readCap('40%')],
          at: M.capAt(606, 50, 1000, 6), above: M.capAt(10, 50, 1000, 0), noColumn: M.capAt(606, 50, 0, 6),
          up: M.capStep(400, -1, 1000), down: M.capStep(400, 1, 1000), floor: M.capStep(100, -1, 1000), stepNoColumn: M.capStep(400, 1, 0),
          css: M.capCss(0.436), words: [M.capWords(null), M.capWords(0.55), M.capWords(null, 0.56), M.capWords(0.3, 0.56), M.capWords(null, NaN)],
          // An idle deck (98px) in columns 1308, 1000 and 768px tall; one with a card; one at the least that holds more.
          useful: [M.capUseful(98, 1308, false), M.capUseful(98, 1000, false), M.capUseful(98, 768, false),
                   M.capUseful(276, 1308, false), M.capUseful(157, 1308, true), M.capUseful(98, 0, false)],
        });
    """)
    assert o["auto"] == 0.4 and o["least"] == 0.12 and o["most"] == 0.72
    assert o["kept"] == 0.5 and o["low"] == 0.12 and o["high"] == 0.72
    assert o["shortColumn"] == 0.24, "never less than 96px of board, however short the column"
    assert o["junk"] == [None, None, None, None]
    assert o["read"] == [0.52, None, None, None, None, None, None], "a damaged saved share means automatic"
    assert o["at"] == 0.55 and o["above"] == 0.12 and o["noColumn"] is None
    assert o["up"] == 0.376 and o["down"] == 0.424 and o["floor"] == 0.12 and o["stepNoColumn"] is None
    assert o["css"] == "43.6%"
    assert o["useful"] == [False, False, False, True, True, True], "the grip is offered only where it can change something"
    assert o["words"] == [{"now": 40, "text": "Automatic"}, {"now": 55, "text": "Board up to 55% of the page"},
                          {"now": 56, "text": "Automatic"}, {"now": 30, "text": "Board up to 30% of the page"},
                          {"now": 40, "text": "Automatic"}]


def test_home_is_a_strip_and_a_goals_sections_sit_in_two_columns(box):
    o = _run(box, _PREAMBLE, """
        server.tasks = [GOAL, ASK, DONE];
        D.mountDeck();
        await settle();
        const board = document.getElementById('apollo-deck').querySelector('.apo-deck-board');
        const strip = board.querySelector('.apo-strip');
        const home = {
          alone: board.childNodes.length === 1 && board.childNodes[0] === strip,
          parts: strip.childNodes.map((n) => n.className),
          top: strip.childNodes[0].childNodes.map((n) => [n.tagName, n.className, n.textContent]),
          titles: texts(strip, '.apo-deck-sec-t'),
          rows: texts(strip, '.apo-row'),
        };
        await D.openGoal('g1');
        await settle();
        const secs = board.querySelector('.apo-board-secs');
        const goal = {
          order: board.childNodes.map((n) => n.className),
          cols: secs.childNodes.map((c) => [c.className, c.childNodes.map((x) => x.querySelector('.apo-deck-sec-t').textContent)]),
        };
        D.unmountDeck();
        out({ home, goal });
    """)
    home = o["home"]
    assert home["alone"] is True
    assert home["parts"] == ["apo-strip-top", "apo-deck-sec", "apo-deck-sec"]
    assert home["top"] == [["H3", "apo-board-t", "1 thing needs you"],
                           ["P", "apo-board-meta", "12k tokens on paid models"]]
    assert home["titles"] == ["Running now", "Since you last looked"]
    assert any("Ship the re-theme" in r and "Forge" in r for r in home["rows"])
    goal = o["goal"]
    # The head, the sections in two columns, then the lead's own chat.
    assert goal["order"] == ["apo-board-h", "apo-board-secs", "tc-stub"]
    assert [c[0] for c in goal["cols"]] == ["apo-board-col", "apo-board-col"]
    what, who = (c[1] for c in goal["cols"])
    assert what[0] == "Next" and what[1].startswith("Plan"), what
    assert who == ["Team", "On it now", "Handoffs"]


def test_the_handle_sets_the_decks_share_keeps_it_and_gives_it_back(box):
    o = _run(box, _PREAMBLE, """
        const KEY = 'pantheon.apollo.deckCap';
        localStorage.setItem(KEY, '0.5');
        server.tasks = [GOAL];
        D.mountDeck();
        await settle();
        const deck = document.getElementById('apollo-deck');
        const kids = P.cc.childNodes;
        const bar = kids[kids.indexOf(deck) + 1];
        const share = () => deck.style.getPropertyValue('--apo-deck-cap');
        const said = () => [bar.getAttribute('aria-valuenow'), bar.getAttribute('aria-valuetext')];
        const at = { cls: bar.className, role: bar.getAttribute('role'), way: bar.getAttribute('aria-orientation'),
                     label: bar.getAttribute('aria-label'), range: [bar.getAttribute('aria-valuemin'), bar.getAttribute('aria-valuemax')],
                     tab: bar.tabIndex, tip: bar.title, restored: share(), said: said() };
        // A column 1000px tall; the deck from 50 to 450, and its board holds
        // more than its row shows.
        const board = deck.querySelector('.apo-deck-board');
        board.scrollHeight = 900; board.clientHeight = 380;
        P.cc.getBoundingClientRect = () => ({ top: 0, bottom: 1000, height: 1000 });
        deck.getBoundingClientRect = () => ({ top: 50, bottom: 450, height: 400 });
        const key = (k) => bar.dispatchEvent({ type: 'keydown', key: k, preventDefault() {} });
        const down = (y, button = 0) => bar.dispatchEvent({ type: 'pointerdown', button, clientY: y, pointerId: 1, preventDefault() {} });

        down(456, 2);
        const otherButton = bar.classList.contains('apo-splitting');
        down(456);
        const held = bar.classList.contains('apo-splitting');
        document.dispatchEvent({ type: 'pointermove', clientY: 656 });
        const dragging = [share(), localStorage.getItem(KEY)];
        document.dispatchEvent({ type: 'pointerup' });
        const dropped = [share(), localStorage.getItem(KEY), bar.classList.contains('apo-splitting'), said()];
        document.dispatchEvent({ type: 'pointermove', clientY: 300 });
        const afterDrop = share();

        key('ArrowUp');
        const up = [share(), localStorage.getItem(KEY)];
        key('ArrowDown');
        const dn = [share(), localStorage.getItem(KEY)];
        key('a');
        const other = share();
        key('Enter');
        const reset = [share(), localStorage.getItem(KEY), said()];
        // A press that drags nowhere sets nothing.
        down(456);
        document.dispatchEvent({ type: 'pointerup' });
        const pressOnly = [share(), localStorage.getItem(KEY)];
        // Only the pointer that took hold moves it or lets it go.
        const wired = () => ['pointermove', 'pointerup', 'pointercancel'].map((t) => (document.listeners[t] || []).length);
        const idleWires = wired();
        down(456);
        document.dispatchEvent({ type: 'pointermove', clientY: 906, pointerId: 77 });
        const otherMoved = share();
        document.dispatchEvent({ type: 'pointerup', pointerId: 77 });
        const otherUp = [bar.classList.contains('apo-splitting'), localStorage.getItem(KEY)];
        down(300);                                                             // a second press while one is held: not a new drag
        const oneDrag = wired().map((n, i) => n - idleWires[i]);
        document.dispatchEvent({ type: 'pointermove', clientY: 556, pointerId: 1 });
        const mineMoved = share();
        bar.dispatchEvent({ type: 'lostpointercapture' });                     // the capture went (the window lost the pointer)
        const lost = [bar.classList.contains('apo-splitting'), localStorage.getItem(KEY), wired().map((n, i) => n - idleWires[i])];
        key('Enter');
        key('ArrowDown');
        bar.dispatchEvent({ type: 'dblclick' });
        const twice = [share(), localStorage.getItem(KEY)];

        // The deck leaves the page in the middle of a drag: the drag is let go, and nothing it did is kept.
        down(456);
        document.dispatchEvent({ type: 'pointermove', clientY: 706, pointerId: 1 });
        const midDrag = share();
        localStorage.setItem(KEY, '0.3');
        D.unmountDeck();
        const gone = !P.cc.childNodes.includes(bar) && share() === '';
        document.dispatchEvent({ type: 'pointermove', clientY: 200, pointerId: 1 });
        document.dispatchEvent({ type: 'pointerup', pointerId: 1 });
        const abandoned = [localStorage.getItem(KEY), wired().map((n, i) => n - idleWires[i])];
        // A share nobody could have set is not obeyed.
        localStorage.setItem(KEY, 'banana');
        D.mountDeck();
        await settle();
        const damaged = document.getElementById('apollo-deck').style.getPropertyValue('--apo-deck-cap');
        D.unmountDeck();
        out({ at, otherButton, held, dragging, dropped, afterDrop, up, dn, other, reset, pressOnly, twice, gone, damaged,
              otherMoved, otherUp, oneDrag, mineMoved, lost, midDrag, abandoned });
    """)
    at = o["at"]
    assert at["cls"] == "apo-split" and at["role"] == "separator" and at["way"] == "horizontal"
    assert at["label"] == "Resize Apollo's board" and at["range"] == ["12", "72"] and at["tab"] == 0
    assert "Double-click to reset" in at["tip"]
    assert at["restored"] == "50.0%" and at["said"] == ["50", "Board up to 50% of the page"]
    assert o["otherButton"] is False and o["held"] is True
    # Dragged from just under the deck's foot to 600px down the column: 60%,
    # shown while it moves and saved when it is let go.
    assert o["dragging"] == ["60.0%", "0.5"]
    assert o["dropped"] == ["60.0%", "0.6", False, ["60", "Board up to 60% of the page"]]
    assert o["afterDrop"] == "60.0%", "let go, the pointer no longer moves it"
    # Up starts from where the deck ends (400px): a step shorter. Down from the
    # share when the deck is shorter than it already.
    assert o["up"] == ["37.6%", "0.376"] and o["dn"] == ["42.4%", "0.424"]
    assert o["other"] == "42.4%"
    assert o["reset"] == ["", None, ["40", "Automatic"]]
    assert o["pressOnly"] == ["", None]
    assert o["twice"] == ["", None]
    assert o["gone"] is True and o["damaged"] == ""
    # Another pointer on the page neither steers the drag nor ends it, a second
    # press does not start a second drag, and losing the capture ends it with
    # what was dragged kept (review, 2026-12-02).
    assert o["otherMoved"] == "" and o["otherUp"] == [True, None]
    assert o["oneDrag"] == [1, 1, 1]
    assert o["mineMoved"] == "50.0%"
    assert o["lost"] == [False, "0.5", [0, 0, 0]]
    # Unmounted mid-drag: let go, the listeners gone from the document, and the
    # share that was saved before it is the one still saved.
    assert o["midDrag"] == "65.0%"
    assert o["abandoned"] == ["0.3", [0, 0, 0]], "a drag the page was taken from under saved a share nobody saw"


def test_a_deck_that_shows_all_it_holds_cannot_be_dragged_taller(box):
    """The share is a ceiling, not a height. With everything on show there is
    nothing to make room for, and a pointer below the deck's foot used to set
    the ceiling to wherever it stopped: dragging an idle board *down* 150px
    saved 25%, under the automatic 40%, and the next goal opened into less
    room than if the handle had never been touched."""
    o = _run(box, _PREAMBLE, """
        const KEY = 'pantheon.apollo.deckCap';
        server.tasks = [GOAL];
        D.mountDeck();
        await settle();
        const deck = document.getElementById('apollo-deck');
        const kids = P.cc.childNodes;
        const bar = kids[kids.indexOf(deck) + 1];
        const share = () => deck.style.getPropertyValue('--apo-deck-cap');
        const now = () => [share(), localStorage.getItem(KEY)];
        const key = (k) => bar.dispatchEvent({ type: 'keydown', key: k, preventDefault() {} });
        const down = (y) => bar.dispatchEvent({ type: 'pointerdown', button: 0, clientY: y, pointerId: 1, preventDefault() {} });
        const to = (y) => document.dispatchEvent({ type: 'pointermove', clientY: y });
        const up = () => document.dispatchEvent({ type: 'pointerup' });
        P.cc.getBoundingClientRect = () => ({ top: 0, bottom: 1000, height: 1000 });
        const tall = (h) => { deck.getBoundingClientRect = () => ({ top: 50, bottom: 50 + h, height: h }); };

        // 250px of deck, nothing held back, no share set.
        tall(250);
        down(306); to(456); const draggedDown = now(); up();
        const afterDown = now();
        key('ArrowDown');
        const keyDown = now();
        // Up is still a shorter deck, and it shows at once.
        down(306); to(206);
        const draggedUp = share();
        // Back below where it started in the same drag: as it was, not wherever the pointer is.
        to(700);
        const backDown = share();
        up();
        const afterBack = now();
        // A saved share is kept the same way.
        localStorage.setItem(KEY, '0.3');
        D.unmountDeck(); D.mountDeck(); await settle();
        const deck2 = document.getElementById('apollo-deck');
        const bar2 = P.cc.childNodes[P.cc.childNodes.indexOf(deck2) + 1];
        deck2.getBoundingClientRect = () => ({ top: 50, bottom: 300, height: 250 });
        bar2.dispatchEvent({ type: 'pointerdown', button: 0, clientY: 306, pointerId: 1, preventDefault() {} });
        to(206); to(500); up();
        const kept = [deck2.style.getPropertyValue('--apo-deck-cap'), localStorage.getItem(KEY)];
        // Already as short as the handle makes it (12% of 1000): Up has nothing to take.
        deck2.getBoundingClientRect = () => ({ top: 50, bottom: 170, height: 120 });
        bar2.dispatchEvent({ type: 'keydown', key: 'ArrowUp', preventDefault() {} });
        const atFloor = [deck2.style.getPropertyValue('--apo-deck-cap'), localStorage.getItem(KEY)];
        D.unmountDeck();
        out({ draggedDown, afterDown, keyDown, draggedUp, backDown, afterBack, kept, atFloor });
    """)
    assert o["draggedDown"] == ["", None] and o["afterDown"] == ["", None], "it saved 40% under where the pointer stopped"
    assert o["keyDown"] == ["", None]
    assert o["draggedUp"] == "15.0%"
    assert o["backDown"] == "" and o["afterBack"] == ["", None]
    assert o["kept"] == ["30.0%", "0.3"]
    assert o["atFloor"] == ["30.0%", "0.3"]


def test_the_grip_is_offered_only_where_it_can_change_something(box):
    """An idle board is two lines tall, shorter than the least the handle sets,
    and shows all it holds: no drag and no key could change it, so no grip is
    shown ("every control does something visible within a second")."""
    o = _run(box, _PREAMBLE, """
        const all = [];
        globalThis.ResizeObserver = class {
          constructor(fn) { this.fn = fn; this.seen = []; this.off = false; all.push(this); }
          observe(el) { this.seen.push(el); }
          disconnect() { this.off = true; }
        };
        server.tasks = [GOAL];
        D.mountDeck();
        await settle();
        const deck = document.getElementById('apollo-deck');
        const bar = P.cc.childNodes[P.cc.childNodes.indexOf(deck) + 1];
        const ro = all.find((r) => r.seen.includes(deck));
        const board = deck.querySelector('.apo-deck-board');
        const idle = () => bar.classList.contains('apo-split-idle');
        const upOnly = () => bar.classList.contains('apo-split-full');
        P.cc.getBoundingClientRect = () => ({ top: 0, bottom: 1000, height: 1000 });
        const tall = (h) => { deck.getBoundingClientRect = () => ({ top: 50, bottom: 50 + h, height: h }); ro.fn(); };
        const watched = ro.seen.length === 2 && ro.seen.includes(P.cc);
        tall(98);  const short = idle();          // an idle Home: under the least the handle sets (120)
        tall(276); const card = idle();           // a card came: it can be made shorter
        const cardUpOnly = upOnly();              // ... and only shorter: all of it is on show
        tall(130); const least = idle();          // within a step of the least, all on show
        board.scrollHeight = 600; board.clientHeight = 96; ro.fn();
        const heldBack = idle();                  // at the least, but there is more: it can be made taller
        const heldBackUpOnly = upOnly();
        board.scrollHeight = 96; tall(98);
        const again = idle();
        // What the deck holds outgrows its share without the deck changing size:
        // no observer reports that, so the pointer arriving reads it again.
        tall(400);
        board.scrollHeight = 900; board.clientHeight = 380;
        const stale = upOnly();
        bar.dispatchEvent({ type: 'pointerenter' });
        const onArrival = upOnly();
        D.unmountDeck();
        out({ watched, short, card, cardUpOnly, least, heldBack, heldBackUpOnly, again, stale, onArrival, off: ro.off });
    """)
    assert o["watched"] is True and o["off"] is True
    assert o["short"] is True and o["again"] is True
    assert o["card"] is False and o["heldBack"] is False
    assert o["least"] is True
    # A deck that shows all it holds cannot be dragged taller, and the handle's
    # pointer says so (`.apo-split-full`: up only) in place of lighting up for a
    # drag that does nothing.
    assert o["cardUpOnly"] is True and o["heldBackUpOnly"] is False
    assert o["stale"] is True and o["onArrival"] is False


def test_a_waiting_card_is_not_scrolled_away_to_show_the_board(box):
    """In one column the deck scrolls, and Home or a goal pressed in the rail
    scrolls it to the board's head. With the deck held to its share (360px at
    1440 by 900, where it had 464px) that put a waiting approval's title and
    command above the deck's edge and left Allow once and Deny in view (real
    browser, 2026-12-03). Where the card and the board's head both fit, the
    deck stops at the card's first line; where they do not, the board the
    person pressed for still wins.

    Only with the control pane in the sidebar's place, where the board comes
    straight after Needs you (review, 2026-12-03). With the pane in the deck,
    which is always so on a phone, it sits between the two: before anything is
    said a phone's deck has the page (602px at 390 by 844), a short card, the
    pane and 72px all fit in it, and the board that was pressed for came 440px
    down the deck where it had come to the top. A phone is as it was.

    And the card is not left cut either: Home pressed with the deck scrolled
    down a goal's board leaves Home's head in view under the deck's edge and
    the card half above it, which is the same picture."""
    o = _run(box, _PREAMBLE, """
        server.tasks = [GOAL, ASK];
        D.mountDeck();
        await settle();
        const deck = document.getElementById('apollo-deck');
        const board = deck.querySelector('.apo-deck-board');
        const card = deck.querySelector('.apo-need');
        // Where each is in the deck as it stands, scrolled `at` already.
        const lay = (deckTall, cardAt, boardAt, holds, at = 0) => {
          deck.getBoundingClientRect = () => ({ top: 100, bottom: 100 + deckTall, height: deckTall });
          card.getBoundingClientRect = () => ({ top: 100 + cardAt, bottom: 100 + cardAt + 175, height: 175 });
          board.getBoundingClientRect = () => ({ top: 100 + boardAt, bottom: 100 + boardAt + 222, height: 222 });
          deck.clientHeight = deckTall; deck.scrollHeight = holds; deck.scrollTop = at;
        };
        const inTheDeck = deck.classList.contains('rail-out') === false;      // no sidebar on this page: the pane is in the deck
        deck.classList.add('rail-out');                                        // the pane in the sidebar's place
        // The workspace open at 1440 by 900: Needs you, then the board, in 360px.
        lay(360, 46, 245, 480);
        await D.openGoal(null);
        const both = deck.scrollTop;
        // The card and 72px of the board's head, with room to spare.
        lay(360, 46, 280, 600);
        await D.openGoal(null);
        const snug = deck.scrollTop;
        // The card and the board fit, the board's head does not: the board.
        lay(360, 46, 345, 700);
        await D.openGoal(null);
        const noHead = deck.scrollTop;
        // Needs you, the goals, then the board, in 414px: no room for both.
        lay(414, 46, 536, 780);
        await D.openGoal(null);
        const noRoom = deck.scrollTop;
        // A card further down than the board's head is not what the deck stops at.
        lay(360, 300, 245, 700);
        await D.openGoal(null);
        const cardBelow = deck.scrollTop;
        // Home pressed with the deck scrolled down a goal: the board's head is in the top third, the card cut above the edge.
        lay(360, -139, 105, 540, 177);
        await D.openGoal(null);
        const cardCut = deck.scrollTop;
        // The pane in the deck (a phone before anything is said): the card, the pane, then the board, and all would fit.
        deck.classList.remove('rail-out');
        lay(602, 38, 474, 1100);
        await D.openGoal(null);
        const phone = deck.scrollTop;
        deck.classList.add('rail-out');
        lay(602, 38, 474, 1100);
        await D.openGoal(null);
        const sameBesideTheSidebar = deck.scrollTop;
        // The board's head already in the deck's top third: nothing moves.
        lay(360, 46, 110, 480);
        await D.openGoal(null);
        const inView = deck.scrollTop;
        // Nothing waits: to the board's head, as before.
        server.tasks = [GOAL];
        await D.refresh(); await settle();
        const gone = deck.querySelector('.apo-need') === null;
        lay(360, 46, 245, 480);
        await D.openGoal(null);
        const noCard = deck.scrollTop;
        D.unmountDeck();
        out({ hadCard: !!card, inTheDeck, both, snug, noHead, noRoom, cardBelow, cardCut, phone, sameBesideTheSidebar, inView, gone, noCard });
    """)
    assert o["hadCard"] is True and o["gone"] is True and o["inTheDeck"] is True
    assert o["both"] == 42, "the card's first line at the deck's top, the board's head under it"
    assert o["snug"] == 42
    assert o["noHead"] == 341, "the card and a board whose head is out of sight: the board that was pressed for"
    assert o["noRoom"] == 532, "no room for both: the board that was pressed for"
    assert o["cardBelow"] == 241
    assert o["cardCut"] == 34, "the board's head was in view and the card above it cut by the deck's edge"
    assert o["phone"] == 470, "a phone is as it was: the board that was pressed for, at the top"
    assert o["sameBesideTheSidebar"] == 34, "the same deck with the board straight under Needs you stops at the card"
    assert o["inView"] == 0
    assert o["noCard"] == 241


def test_automatic_is_the_share_the_stylesheet_gives_the_deck(box):
    """Where a card waits in the strip over the board the stylesheet gives the
    deck half the page (`--apo-deck-auto: 50%`), not 40%. The handle says the share the deck
    has, and a step taller starts from it."""
    o = _run(box, _PREAMBLE, """
        const all = [];
        globalThis.ResizeObserver = class {
          constructor(fn) { this.fn = fn; this.seen = []; all.push(this); }
          observe(el) { this.seen.push(el); }
          disconnect() {}
        };
        let sheet = ' 50%';
        globalThis.getComputedStyle = (el) => ({ getPropertyValue: (k) => (k === '--apo-deck-auto' ? sheet : '') });
        server.tasks = [GOAL];
        D.mountDeck();
        await settle();
        const deck = document.getElementById('apollo-deck');
        const bar = P.cc.childNodes[P.cc.childNodes.indexOf(deck) + 1];
        const ro = all.find((r) => r.seen.includes(deck));
        const said = () => [bar.getAttribute('aria-valuenow'), bar.getAttribute('aria-valuetext')];
        const first = said();
        // The card is answered: the stylesheet's share is 40% again, and the handle says so when the deck's height follows.
        sheet = '40%'; ro.fn();
        const after = said();
        sheet = ''; ro.fn();
        const unread = said();
        // A step taller, from the half the deck has and not from 40%.
        sheet = '50%';
        const board = deck.querySelector('.apo-deck-board');
        board.scrollHeight = 900; board.clientHeight = 380;
        P.cc.getBoundingClientRect = () => ({ top: 0, bottom: 1000, height: 1000 });
        deck.getBoundingClientRect = () => ({ top: 50, bottom: 520, height: 470 });
        bar.dispatchEvent({ type: 'keydown', key: 'ArrowDown', preventDefault() {} });
        const stepped = [deck.style.getPropertyValue('--apo-deck-cap'), said()];
        D.unmountDeck();
        delete globalThis.getComputedStyle;
        out({ first, after, unread, stepped });
    """)
    assert o["first"] == ["50", "Automatic"]
    assert o["after"] == ["40", "Automatic"]
    assert o["unread"] == ["40", "Automatic"], "a stylesheet that says nothing means 40%"
    assert o["stepped"] == ["52.4%", ["52", "Board up to 52% of the page"]], "a step from the half it has (500px), not from where a 40% deck would end"


def test_the_conversation_keeps_its_newest_line_while_its_box_changes_height(box):
    """The conversation has what the deck leaves, and the deck's height follows
    what it holds. A box that gets shorter keeps its scroll offset, so the
    newest lines slid out under the command line with nothing to say so.

    Where the person was is read from the thread as it stood before its box
    changed, not kept from the last scroll (review, 2026-12-02): a new
    conversation, or one that fits its box, fires no scroll, and a flag left
    from the conversation before cut the newest reply off. And a reader who is
    left where they were is not left without a word: the page's own listeners
    hear a scroll, which is what its jump-to-latest button reads on."""
    o = _run(box, _PREAMBLE, """
        const all = [];
        globalThis.ResizeObserver = class {
          constructor(fn) { this.fn = fn; this.seen = []; this.off = false; all.push(this); }
          observe(el) { this.seen.push(el); }
          disconnect() { this.off = true; }
        };
        const h = P.hist;
        let heard = 0;
        h.addEventListener('scroll', () => { heard += 1; });
        h.scrollHeight = 2000; h.clientHeight = 900; h.scrollTop = 1100;      // on the newest line
        server.tasks = [GOAL];
        D.mountDeck();
        await settle();
        const ro = all.find((r) => r.seen.includes(h));
        h.clientHeight = 500; ro.fn();                                         // the deck took its room
        const followed = [h.scrollTop, heard];
        h.scrollTop = 1500;                                                    // still there
        ro.fn();
        const sameHeight = [h.scrollTop, heard];
        h.scrollTop = 300;                                                     // scrolled up to read; no scroll event is needed to know
        h.clientHeight = 350; ro.fn();
        const reading = [h.scrollTop, heard];
        h.clientHeight = 700; ro.fn();
        const stillReading = [h.scrollTop, heard];
        h.scrollTop = 1290;                                                    // back within a few lines of the end (2000 - 1290 - 700 = 10)
        h.clientHeight = 420; ro.fn();
        const backAtEnd = h.scrollTop;
        h.scrollTop = 1520;                                                    // 60px short of the end is still the end (2000 - 1520 - 420)
        h.clientHeight = 410; ro.fn();
        const aFewLines = h.scrollTop;
        h.scrollTop = 1490; heard = 0;                                         // 100px short of it is reading (2000 - 1490 - 410)
        h.clientHeight = 400; ro.fn();
        const aScreenUp = [h.scrollTop, heard];
        // A new conversation that fits its box, after the old one was read to its
        // first line: scrollTop was 0 and is 0, and nothing scrolled.
        h.scrollHeight = 600; h.clientHeight = 900; h.scrollTop = 0; ro.fn();
        heard = 0;
        h.clientHeight = 480; ro.fn();                                         // a goal opens: 600 of thread in 480 of box
        const fresh = [h.scrollTop, heard];
        const watching = ro.seen.length === 1 && ro.seen[0] === h && (h.listeners.scroll || []).length === 1;
        D.unmountDeck();
        out({ followed, sameHeight, reading, stillReading, backAtEnd, aFewLines, aScreenUp, fresh, watching, off: all.every((r) => r.off), left: (h.listeners.scroll || []).length });
    """)
    assert o["followed"] == [2000, 0], "on the newest line before, and after"
    assert o["sameHeight"] == [1500, 0], "no change of height, nothing to do"
    assert o["reading"] == [300, 1], "someone reading further up is left where they are, and the page is told"
    assert o["stillReading"] == [300, 2]
    assert o["backAtEnd"] == 2000
    assert o["aFewLines"] == 2000
    assert o["aScreenUp"] == [1490, 1], "a hundred pixels up is someone reading, not someone at the end"
    assert o["fresh"] == [600, 0], "the newest reply of a new conversation was cut off under the command line"
    # It listens to nothing on the thread: the one listener there is this test's.
    assert o["watching"] is True and o["off"] is True and o["left"] == 1


def test_the_conversations_box_is_read_before_the_deck_takes_its_room(box):
    """Coming to Apollo's page, the thread was drawn in a box the deck is about
    to shorten. Where the person was is read against the box they were in, so
    it is read before the deck goes on the page: read after, someone on the
    newest line is the deck's height short of it and is left there."""
    o = _run(box, _PREAMBLE, """
        const all = [];
        globalThis.ResizeObserver = class {
          constructor(fn) { this.fn = fn; this.seen = []; all.push(this); }
          observe(el) { this.seen.push(el); }
          disconnect() {}
        };
        const h = P.hist;
        // As a browser has it: the deck on the page takes 400px of the thread's box.
        Object.defineProperty(h, 'clientHeight', { get: () => (document.getElementById('apollo-deck') ? 500 : 900) });
        h.scrollHeight = 2000; h.scrollTop = 1100;                             // on the newest line of the 900px box
        server.tasks = [GOAL];
        D.mountDeck();
        await settle();
        all.find((r) => r.seen.includes(h)).fn();
        const at = h.scrollTop;
        D.unmountDeck();
        out({ at });
    """)
    assert o["at"] == 2000, "switching to Apollo left the thread above its newest line"


def test_home_shows_the_current_readout_while_refreshing_and_never_borrows_it_from_another_space(box):
    o = _run(box, _PREAMBLE, """
        window.sessionModule = { getCurrentSessionId: () => 'sample-chat' };
        server.tasks = [GOAL, ASK];
        const deck = D.mountDeck();
        await D.openGoal(GOAL.id);
        await settle();
        const fetch = globalThis.fetch;
        let finish;
        const home = document.getElementById('apollo-control').querySelector('.apo-home');
        const board = deck.querySelector('.apo-deck-board');
        globalThis.fetch = (url, opts) => url.startsWith('/api/apollo/tasks?')
            ? new Promise(resolve => { finish = () => resolve(fetch(url, opts)); }) : fetch(url, opts);
        home.click();
        const instant = { strip: !!board.querySelector('.apo-strip'), goal: !!board.querySelector('.apo-board-h'),
                          summary: board.querySelector('.apo-board-t')?.textContent,
                          pending: deck.querySelector('.apo-deck-status').textContent };
        server.tasks = [];
        finish();
        await settle();
        const settled = board.querySelector('.apo-board-t')?.textContent;
        space.id = 'another-space';
        home.click();
        const inherited = !!board.querySelector('.apo-strip');
        finish();
        await settle();
        D.unmountDeck();
        out({ instant, settled, inherited });
    """)
    assert o["instant"] == {"strip": True, "goal": False, "summary": "1 thing needs you",
                            "pending": "Refreshing goals…"}
    assert o["settled"] == "Nothing running. Give Apollo a goal."
    assert o["inherited"] is False
