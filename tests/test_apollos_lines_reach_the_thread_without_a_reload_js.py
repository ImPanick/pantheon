# SPDX-License-Identifier: AGPL-3.0-or-later
"""Apollo's lines about a goal reach the thread without a reload, each with its goal's row.

The owner's brief (2026-11-25): Apollo answers a goal with "a one-line on it",
reports "done as one line with outputs", and the chat is "the main chat
timeline with compact goal rows under the message that started them".

Those lines are saved by the run that produced them (`src/apollo/chat.py:
post_line`), not streamed by a reply, so the open thread never drew one: a goal
that finished said so in the chat only after the page was loaded again, and
nothing in the thread led back to the goal.

Two halves, both under node:

  * `sessions.js: showPostedLines` (cut out of the module with
    `tests/helpers/js_source` and run against a stubbed thread): the lines no
    bubble on the page has yet are drawn, in order, once, and never while a
    reply is being written into the chat;
  * the deck (`apolloDeck.js`) against a stubbed server: it asks for the lines
    when a goal has moved, puts the goal's row under Apollo's first line about
    each goal, keeps the row as the goal moves, opens the goal on a press, and
    takes its rows away when it leaves.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_tool_effect_surfaces_js import _make_sandbox, _run  # noqa: E402
from tests.helpers.js_source import js_code, js_definition  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "static" / "js"
DECK = JS / "apolloDeck.js"
SESSIONS = (JS / "sessions.js").read_text(encoding="utf-8")
CODE = js_code(SESSIONS)

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")


def _cut(signature: str) -> str:
    return js_definition(SESSIONS, CODE.index(signature))


# ── the thread's half ──────────────────────────────────────────────────────

_THREAD = r"""
const drawn = [];
const asked = [];
const world = { id: 's-apollo', streaming: false, active: false, history: [], model: 'local-model',
                scrollTop: 0, scrolled: 0, ok: true };
let currentSessionId = world.id;
const _streamingSessions = { has: (id) => world.streaming && id === world.id };
const _researchingSessions = { has: () => false };
const box = {
  bubbles: [],
  get scrollHeight() { return 1000; }, get clientHeight() { return 400; },
  get scrollTop() { return world.scrollTop; },
  querySelectorAll(sel) { return sel === '[data-db-id]' ? this.bubbles : []; },
};
const document = { getElementById: (id) => (id === 'chat-history' ? box : null) };
const window = { chatModule: { hasActiveStream: (id) => world.active && id === world.id } };
const uiModule = { scrollHistoryInstant() { world.scrolled += 1; } };
const console = { warn() {}, log: globalThis.console.log };
const _historyUrl = (id, { limit }) => `/api/history/${id}?limit=${limit}`;
const fetch = async (url) => {
  asked.push(url);
  if (world.onFetch) world.onFetch();
  return { ok: world.ok, json: async () => ({ history: world.history, model: world.model }) };
};
function _renderHistoryMessage(msg, modelName) {
  if (msg.content === 'boom') throw new Error('a bubble that cannot be drawn');
  drawn.push([msg.metadata._db_id, msg.content, modelName]);
  box.bubbles.push({ dataset: { dbId: String(msg.metadata._db_id) } });
}
const line = (id, content, metadata = { source: 'apollo', apollo_task_id: 'g1' }, role = 'assistant') =>
  ({ role, content, metadata: { ...metadata, _db_id: id } });
"""


def _thread(script: str) -> dict:
    code = (_THREAD + _cut("function _isPostedLine(") + "\n"
            + _cut("export async function showPostedLines(").replace("export async function", "async function")
            + "\n" + textwrap.dedent(script))
    proc = subprocess.run(["node", "--input-type=module", "-e", code], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_a_line_apollo_posted_is_drawn_once_in_order_under_what_is_there():
    o = _thread("""
        box.bubbles.push({ dataset: { dbId: 'm1' } });
        world.history = [
          line('m1', 'On it: “Install Docker”. Ops lead is leading.'),
          { role: 'user', content: 'thanks', metadata: { _db_id: 'm2' } },
          line('m3', 'A reply the model wrote', {}),
          line('m4', '“Install Docker” needs you: the lead stopped.', { apollo_task: 'g1', kind: 'run_failed' }),
          line('m5', 'Done: Install Docker. Docker 29.1.3 is installed.'),
          line('m6', 'Morning. Two goals are open.', { apollo: 'checkin' }),
          line('m7', 'no id yet', { source: 'apollo' }),
        ];
        world.history[6].metadata._db_id = null;
        const first = await showPostedLines();
        const again = await showPostedLines();
        console.log(JSON.stringify({ first, again, drawn, asked, scrolled: world.scrolled }));
    """)
    assert o["first"] == 3 and o["again"] == 0, "what the page already has is never drawn a second time"
    assert o["drawn"] == [["m4", "“Install Docker” needs you: the lead stopped.", "local-model"],
                          ["m5", "Done: Install Docker. Docker 29.1.3 is installed.", "local-model"],
                          ["m6", "Morning. Two goals are open.", "local-model"]]
    assert o["asked"] == ["/api/history/s-apollo?limit=12"] * 2, "the newest few messages, not the whole thread"
    assert o["scrolled"] == 0, "someone reading further up is left where they are"


def test_nothing_is_drawn_while_a_reply_is_being_written_into_the_chat():
    o = _thread("""
        world.history = [line('m5', 'Done: Install Docker.')];
        world.active = true;
        const whileActive = await showPostedLines();
        world.active = false; world.streaming = true;
        const whileStreaming = await showPostedLines();
        world.streaming = false;
        // A reply starts while the lines are being read: still nothing.
        world.onFetch = () => { world.active = true; };
        const startedMeanwhile = await showPostedLines();
        world.onFetch = null; world.active = false;
        // The person opens another chat while the lines are being read.
        world.onFetch = () => { currentSessionId = 's-other'; };
        const leftMeanwhile = await showPostedLines();
        world.onFetch = null; currentSessionId = world.id;
        world.scrollTop = 560;
        const after = await showPostedLines();
        console.log(JSON.stringify({ whileActive, whileStreaming, startedMeanwhile, leftMeanwhile, after,
                                     asked: asked.length, drawn: drawn.length, scrolled: world.scrolled }));
    """)
    assert (o["whileActive"], o["whileStreaming"]) == (0, 0)
    assert o["startedMeanwhile"] == 0 and o["leftMeanwhile"] == 0
    assert o["asked"] == 3, "a chat that is being written into is not even asked about"
    assert o["after"] == 1 and o["drawn"] == 1
    assert o["scrolled"] == 1, "someone at the end of the thread follows the new line down"


def test_a_failed_read_or_a_bubble_that_cannot_be_drawn_stops_nothing():
    o = _thread("""
        world.ok = false;
        const refused = await showPostedLines();
        world.ok = true;
        world.history = [line('m8', 'boom'), line('m9', 'Done: the second goal.')];
        const partly = await showPostedLines();
        currentSessionId = null;
        const noChat = await showPostedLines();
        console.log(JSON.stringify({ refused, partly, noChat, drawn }));
    """)
    assert o["refused"] == 0 and o["noChat"] == 0
    assert o["partly"] == 1 and [d[0] for d in o["drawn"]] == ["m9"]


def test_lines_older_than_the_page_reaches_are_the_pagers_so_a_phone_keeps_its_order():
    """A phone draws the newest 8 rows and this reads 12. Every posted line
    among the four older rows was "one no bubble has yet": it was drawn under
    the newest message, as if Apollo had just said it, and a second time in
    its place when the person scrolled up."""
    o = _thread("""
        const rows = [];
        for (let n = 1; n <= 12; n += 1) rows.push(line('m' + n, 'On it: goal ' + n));
        for (let n = 5; n <= 12; n += 1) box.bubbles.push({ dataset: { dbId: 'm' + n } });
        world.history = rows;
        const nothingNew = await showPostedLines();
        world.history = rows.slice(1).concat([line('m13', 'Done: goal 12.')]);
        const oneNew = await showPostedLines();
        console.log(JSON.stringify({ nothingNew, oneNew, drawn: drawn.map((d) => d[0]) }));
    """)
    assert o["nothingNew"] == 0, "older lines are the pager's to draw, in their place"
    assert o["oneNew"] == 1 and o["drawn"] == ["m13"]


def test_a_line_that_landed_while_a_reply_was_being_written_is_drawn_once_the_reply_is_done():
    """Nothing is drawn while a reply is written, and the reply is saved when
    it ends, so it sorts after a line that landed during it. The rule that
    kept a phone in order drew only what came after the newest row on the
    page: that row was now the reply, and the Done line under it was never
    drawn, on that poll or any later one. The same for a line that landed in
    the seconds before the person pressed send. What is the pager's is what
    is older than the page reaches, not what is older than its newest row."""
    o = _thread("""
        // The page: the thread as loaded (m1), the person's message (m2, its
        // id from `user_message_saved`) and the streamed reply (m4, its id
        // from `message_saved`).
        box.bubbles.push({ dataset: { dbId: 'm1' } });
        box.bubbles.push({ dataset: { dbId: 'm2' } });
        world.history = [line('m1', 'On it: goal.'), { role: 'user', content: 'How is it going?', metadata: { _db_id: 'm2' } }];
        world.active = true;
        world.history.push(line('m3', 'Done: goal. It is finished.'));          // the run lands mid-reply
        const during = await showPostedLines();
        world.history.push({ role: 'assistant', content: 'It is going well.', metadata: { _db_id: 'm4' } });
        box.bubbles.push({ dataset: { dbId: 'm4' } });
        world.active = false;
        const afterReply = await showPostedLines();
        const again = await showPostedLines();
        const midReply = drawn.map((d) => d[0]);

        // A line that landed just before a send: m6 is saved, then the
        // person's m7 and the reply m8 reach the page before the next poll.
        drawn.length = 0;
        world.history.push(line('m6', 'Research lead needs you: which city?'));
        world.history.push({ role: 'user', content: 'And the other goal?', metadata: { _db_id: 'm7' } });
        world.history.push({ role: 'assistant', content: 'Still going.', metadata: { _db_id: 'm8' } });
        box.bubbles.push({ dataset: { dbId: 'm7' } });
        box.bubbles.push({ dataset: { dbId: 'm8' } });
        const beforeSend = await showPostedLines();
        const againAfter = await showPostedLines();
        console.log(JSON.stringify({ during, afterReply, again, midReply, beforeSend, againAfter,
                                     beforeSendDrawn: drawn.map((d) => d[0]) }));
    """)
    assert o["during"] == 0, "nothing while the reply is being written"
    assert (o["afterReply"], o["midReply"]) == (1, ["m3"]), "the line that landed during the reply"
    assert o["again"] == 0, "once"
    assert (o["beforeSend"], o["beforeSendDrawn"]) == (1, ["m6"]), "the line that landed just before a send"
    assert o["againAfter"] == 0


def test_when_more_was_said_than_one_read_holds_it_looks_once_further_back():
    o = _thread("""
        box.bubbles.push({ dataset: { dbId: 'm1' } });
        const all = [line('m1', 'On it.')];
        for (let n = 2; n <= 20; n += 1) all.push(line('m' + n, 'Line ' + n));
        const pages = [];
        world.onFetch = () => {
          const limit = Number(asked[asked.length - 1].split('limit=')[1]);
          pages.push(limit);
          world.history = all.slice(-limit);
        };
        const caughtUp = await showPostedLines();
        // A page whose rows are nowhere in the thread any more: nothing is guessed.
        box.bubbles.length = 0;
        box.bubbles.push({ dataset: { dbId: 'gone' } });
        const lost = await showPostedLines();
        console.log(JSON.stringify({ caughtUp, lost, pages, first: drawn[0][0], last: drawn[drawn.length - 1][0] }));
    """)
    assert o["pages"] == [12, 60, 12, 60]
    assert (o["caughtUp"], o["first"], o["last"]) == (19, "m2", "m20")
    assert o["lost"] == 0


def test_a_drawn_line_about_a_goal_carries_the_goals_id_for_its_row():
    body = _cut("function _renderHistoryMessage(")
    assert "meta.apollo_task_id || meta.apollo_task" in body
    assert "el.dataset.apolloTask = String(goal)" in body
    assert body.rstrip().endswith("return els;\n}") or "return els;" in body


# ── the deck's half ────────────────────────────────────────────────────────

_SHIM = r"""
import { installDom } from './dom.js';
export const document = installDom();
export const log = { calls: [], lines: 0 };
export const server = { tasks: [], team: null };
globalThis.fetch = async (url, opts = {}) => {
  log.calls.push({ method: opts.method || 'GET', url });
  let out = {};
  if (url.startsWith('/api/apollo/tasks?')) out = { tasks: server.tasks };
  else if (url.startsWith('/api/apollo/approvals')) out = { approvals: [] };
  else if (url.endsWith('/team')) out = server.team || { members: [], messages: [] };
  else if (url.endsWith('/run')) out = { status: 'none', steps: [] };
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
  const hist = document.createElement('div'); hist.id = 'chat-history';
  cc.appendChild(hist);
  document.body.appendChild(cc);
  return { cc, hist };
}
/** A bubble as the chat draws one: its words, then its footer. */
export function bubble(hist, words, goal) {
  const msg = document.createElement('div'); msg.className = 'msg msg-ai';
  if (goal) msg.dataset.apolloTask = goal;
  const body = document.createElement('div'); body.className = 'body'; body.textContent = words;
  const foot = document.createElement('div'); foot.className = 'msg-footer';
  msg.appendChild(body); msg.appendChild(foot);
  hist.appendChild(msg);
  return msg;
}
export const T = (id, state, extra = {}) => ({ id, title: `Goal ${id}`, state, lead_agent: 'goal-lead', lead_name: 'Ops lead',
  hire_id: 'h', updated_at: '2026-11-25T09:00:00Z', ...extra });
"""

_STUBS = {
    "ui.js": "export default { showToast() {} };\n",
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
    "sessions.js": (
        "import { log } from './shim.js';\n"
        "export async function showPostedLines() { log.lines += 1; return log.onLines ? log.onLines() : 0; }\n"
        "export function getSessions() { return []; }\n"
        "export function getCurrentSessionId() { return 's-apollo'; }\n"
    ),
}

_PREAMBLE = (
    "import { document, log, server, settle, page, bubble, T } from './shim.js';\n"
    "const D = await import('./apolloDeck.js');\n"
    "const out = (o) => console.log(JSON.stringify(o));\n"
    "const P = page();\n"
    "const rows = () => P.hist.querySelectorAll('.apo-line-goal').map((r) => r.textContent);\n"
)


@pytest.fixture(scope="module")
def box(tmp_path_factory):
    return _make_sandbox(tmp_path_factory.mktemp("apollolines"), DECK, _SHIM, _STUBS)


def test_the_deck_asks_for_the_lines_when_a_goal_has_moved_and_not_on_every_poll(box):
    o = _run(box, _PREAMBLE, """
        server.tasks = [T('g1', 'working')];
        D.mountDeck();
        await settle();
        const atMount = log.lines;
        await D.refresh(); await settle();
        await D.refresh(); await settle();
        const unmoved = log.lines;
        server.tasks = [T('g1', 'done', { updated_at: '2026-11-25T09:05:00Z', outcome: 'Installed.' })];
        await D.refresh(); await settle();
        const moved = log.lines;
        for (let i = 0; i < 6; i++) { await D.refresh(); await settle(4); }
        const later = log.lines;
        D.unmountDeck();
        out({ atMount, unmoved, moved, later });
    """)
    assert o["atMount"] == 1 and o["unmoved"] == 1, "a poll that found nothing moved reads no history"
    assert o["moved"] == 2, "a goal that finished brings its line into the thread on that poll"
    assert o["later"] == 3, "now and then anyway, for a check-in with no goal behind it"


def test_a_goals_row_sits_under_apollos_first_line_about_it_and_moves_with_the_goal(box):
    o = _run(box, _PREAMBLE, """
        const PLAN = [{ text: 'Refresh', done: true }, { text: 'Install', done: false }];
        server.tasks = [T('g1', 'working', { run: { status: 'going' }, progress: { plan: PLAN } }), T('g2', 'needs_you')];
        const onIt = bubble(P.hist, 'On it: “Goal g1”. Ops lead is leading.', 'g1');
        bubble(P.hist, 'A reply the model wrote');
        const asks = bubble(P.hist, '“Goal g2” needs you.', 'g2');
        const gone = bubble(P.hist, 'Done: a goal that was removed.', 'g9');
        D.mountDeck();
        await settle();
        const first = rows();
        const row = onIt.querySelector('.apo-line-goal');
        const placed = onIt.childNodes.map((n) => n.className);
        const label = row.getAttribute('aria-label');
        // The goal finishes and its Done line is drawn: the row stays on the first line and says so.
        server.tasks = [T('g1', 'done', { updated_at: '2026-11-25T09:05:00Z', progress: { plan: PLAN.map((s) => ({ ...s, done: true })) } }),
                        T('g2', 'needs_you')];
        log.onLines = () => { bubble(P.hist, 'Done: Goal g1. Installed.', 'g1'); return 1; };
        await D.refresh(); await settle();
        const second = rows();
        const sameRow = onIt.querySelector('.apo-line-goal') === row;
        row.click();
        await settle();
        const opened = D.openGoalId();
        D.unmountDeck();
        out({ first, placed, label, second, sameRow, opened, left: rows(), bubbles: P.hist.querySelectorAll('.msg').length,
              goneRow: gone.querySelectorAll('.apo-line-goal').length, asksRow: asks.querySelectorAll('.apo-line-goal').length });
    """)
    assert o["first"] == ["Ops lead · Working · 1 of 2 doneOpen", "Ops lead · Needs youOpen"]
    assert o["placed"] == ["body", "apo-line-goal", "msg-footer"], "under the line's words, over its footer"
    assert o["label"] == "Open the goal: Goal g1. Ops lead · Working · 1 of 2 done"
    assert o["second"] == ["Ops lead · Done · 2 of 2 doneOpen", "Ops lead · Needs youOpen"], \
        "one row a goal, on its first line: the Done line under it gets none"
    assert o["sameRow"] is True, "the row is kept and its words changed, not made again"
    assert o["opened"] == "g1"
    assert o["left"] == [] and o["bubbles"] == 5, "leaving Apollo takes the rows away and leaves the chat's bubbles"
    assert o["goneRow"] == 0, "a line about a goal that is gone gets no row"



def test_a_row_drawn_under_someone_on_the_newest_line_leaves_them_on_it(box):
    """A row makes the thread longer, and the rows are drawn in the pass that
    fills the deck, which is the pass the thread's box gets shorter in. Read
    after it, someone who was on the newest line is a few rows short of it, so
    switching to Apollo on a long conversation ended above its last reply
    (real browser, 2026-12-03: 355px short at 1440x900, three goal rows and the
    board's height). The rows ask where the person was before they change
    anything, and put them back; someone reading further up is not moved, and a
    poll that changes no row writes nothing.

    Three rows, as in that report: 108px, which is more than the few lines that
    still count as the end. Asked after two rows (72px) had gone in, the answer
    was still "at the end", and a test of two passed with the question put too
    late (review, 2026-12-03)."""
    o = _run(box, _PREAMBLE, """
        const all = [];
        globalThis.ResizeObserver = class {
          constructor(fn) { this.fn = fn; this.seen = []; all.push(this); }
          observe(el) { this.seen.push(el); }
          disconnect() {}
        };
        const h = P.hist;
        // As a browser has it: each row adds its height to the thread.
        Object.defineProperty(h, 'scrollHeight', { get: () => 859 + 36 * h.querySelectorAll('.apo-line-goal').length });
        let heard = 0;
        h.addEventListener('scroll', () => { heard += 1; });
        h.clientHeight = 537; h.scrollTop = 322;                               // on the newest line: 859 - 322 - 537 = 0
        bubble(P.hist, 'On it: “Goal g1”. Ops lead is leading.', 'g1');
        bubble(P.hist, 'On it: “Goal g2”. Ops lead is leading.', 'g2');
        bubble(P.hist, 'On it: “Goal g3”. Ops lead is leading.', 'g3');
        server.tasks = [T('g1', 'working'), T('g2', 'working'), T('g3', 'working')];
        D.mountDeck();
        h.clientHeight = 290;                                                  // the deck fills in the same pass; nothing has told the observer yet
        await settle();
        const drawn = [rows().length, h.scrollTop, h.scrollHeight];
        const ro = all.find((r) => r.seen.includes(h));
        ro.fn();                                                               // now the observer hears of the shorter box
        const afterBox = [h.scrollTop, heard];
        // A poll that changes no row writes nothing, wherever the person is.
        h.scrollTop = 600;
        await D.refresh(); await settle();
        const nothingMoved = h.scrollTop;
        // Someone reading further up: a goal moves, its row is redrawn, and they stay.
        h.scrollTop = 100;
        server.tasks = [T('g1', 'done', { updated_at: '2026-11-25T09:05:00Z' }), T('g2', 'working'), T('g3', 'working')];
        await D.refresh(); await settle();
        const reading = h.scrollTop;
        // Goals are removed while they are on the newest line: their rows go, and they are still on it.
        h.scrollTop = h.scrollHeight - 290;
        server.tasks = [T('g1', 'done', { updated_at: '2026-11-25T09:05:00Z' })];
        await D.refresh(); await settle();
        const removed = [rows().length, h.scrollTop, h.scrollHeight];
        D.unmountDeck();
        out({ drawn, afterBox, nothingMoved, reading, removed });
    """)
    assert o["drawn"] == [3, 967, 967], "three rows went in under someone on the newest line, and left them above it"
    assert o["afterBox"] == [967, 0], "still on it once the box is known to be shorter, with nobody told to look"
    assert o["nothingMoved"] == 600, "a poll that changed no row moved the thread"
    assert o["reading"] == 100, "someone reading further up was pulled to the end by a row"
    assert o["removed"] == [1, 895, 895]
