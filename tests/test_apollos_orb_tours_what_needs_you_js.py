# SPDX-License-Identifier: AGPL-3.0-or-later
"""Apollo's orb walks the person through what needs them, driven under node:
the real `apolloOrbTour.js`, `apolloOrb.js` and `apolloOrbModel.js` on the
shared DOM shim.

The owner, 2026-12-11: asked "What's demanding my attention the most right
now..", the orb "should pop around the screen showing exactly where the user
should look", with "speech bubbles pop[ping] up out of the orb" that give a
very quick summary, never "BLUF: {message}", in the manner of the guided tours,
with the fit and alignment exact.

The person's own words start it (and only words that ask it); so does Apollo's
`show attention`; a second ask a moment later is the same ask. Each stop is
found where the person already looks (Apollo's deck, the sidebar) before the
pane is opened for what only the pane shows; the orb sits beside the row, the
row is outlined, and the bubble sits beside the orb, its tail on the orb's
centre. ← → step, Done, × and Escape end it and send the orb home, and the
model pointing elsewhere takes over. Nothing waiting is one bubble that says
so. The layout itself is held to its promises over a sweep of phone, tablet
and desktop windows: inside the window, clear of the row and its outline, and
the tail on the orb to the pixel.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_apollos_pane_shows_the_work_and_what_it_knows_js import _SHIM  # noqa: E402
from test_tool_effect_surfaces_js import _make_sandbox, _run  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
TOUR = ROOT / "static" / "js" / "apolloOrbTour.js"

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

# The pane draws the rows only it shows (an offer here) when the tour opens it
# on its main view.
_STUBS = {
    "apolloPane.js": (
        "import { document } from './shim.js';\n"
        "let open = false;\n"
        "export function isApolloPaneOpen() { return open; }\n"
        "export function openApolloPane() { return openApolloPaneMain(); }\n"
        "export function openApolloPaneMain() {\n"
        "  globalThis.paneOpened = (globalThis.paneOpened || 0) + 1;\n"
        "  if (open) return true;\n"
        "  open = true;\n"
        "  const m = document.createElement('div'); m.id = 'apollo-pane-modal';\n"
        "  const row = document.createElement('div'); row.className = 'apo-need apo-offer'; row.dataset.trustId = 'o1';\n"
        "  row.getBoundingClientRect = () => ({ left: 860, top: 420, width: 360, height: 64 });\n"
        "  m.appendChild(row); document.body.appendChild(m);\n"
        "  return true;\n"
        "}\n"
        "export function paneReach() { return 'here'; }\n"
    ),
    "apolloSpaces.js": "export function spaceParam() { return 'top'; }\n",
}

_PREAMBLE = (
    "import { document, Node, routes, settle, sent } from './shim.js';\n"
    "globalThis.innerWidth = 1280; globalThis.innerHeight = 800;\n"
    "{ const on = {}; globalThis.addEventListener = (t, f) => { (on[t] = on[t] || []).push(f); };\n"
    "  globalThis.dispatchEvent = (ev) => { (on[ev.type] || []).slice().forEach((f) => f(ev)); return true; }; }\n"
    # Frames, so the tour's per-frame layout runs.
    "globalThis.requestAnimationFrame = (f) => setTimeout(() => f(Date.now()), 4);\n"
    "globalThis.cancelAnimationFrame = (id) => clearTimeout(id);\n"
    # Descendant selectors and :not(), which the tour's finders use.
    "{ const simple = (n, part) => { const nots = []; const p = part.replace(/:not\\(([^)]*)\\)/g, (_, x) => { nots.push(x); return ''; });\n"
    "    return !!n._matches && n._matches(p) && !nots.some((x) => n._matches(x)); };\n"
    "  const match = (n, parts) => { if (!simple(n, parts[parts.length - 1])) return false;\n"
    "    let i = parts.length - 2; let a = n.parentNode; while (i >= 0 && a) { if (simple(a, parts[i])) i -= 1; a = a.parentNode; } return i < 0; };\n"
    "  Node.prototype.querySelectorAll = function (sel) { const groups = String(sel).split(',').map((s) => s.trim()).filter(Boolean);\n"
    "    return this._walk([]).filter((n) => groups.some((g) => match(n, g.split(/\\s+/)))); }; }\n"
    "routes['GET /api/apollo/state'] = () => [200, { status: { state: 'needs_you' } }];\n"
    "const O = await import('./apolloOrb.js');\n"
    "const M = await import('./apolloOrbModel.js');\n"
    "const orb = () => document.getElementById('apollo-orb');\n"
    "const pos = () => { const m = /translate\\((-?\\d+)px, (-?\\d+)px\\)/.exec(orb().style.transform); return m ? [Number(m[1]), Number(m[2])] : null; };\n"
    "const find = (cls) => document._walk([]).find((n) => n._classes && n._classes().includes(cls));\n"
    "const bubble = () => find('apollo-orb-bubble');\n"
    "const spot = () => find('apollo-orb-spot');\n"
    "const fire = (target, type, detail) => target.dispatchEvent(new CustomEvent(type, { detail }));\n"
    "const press = (act) => { const b = bubble()._walk([]).find((n) => n.dataset && n.dataset.act === act); bubble().dispatchEvent({ type: 'click', target: b }); };\n"
    "const frames = (n = 6) => new Promise((r) => setTimeout(r, 4 * n + 10));\n"
    "const out = (o) => console.log(JSON.stringify(o));\n"
    # What a bubble shows, and where its tail points.
    "const shown = () => { const b = bubble(); if (!b) return null;\n"
    "  const t = b._walk([]).find((n) => n._classes && n._classes().includes('apollo-orb-bubble-tail'));\n"
    "  const tx = (n) => { const e = b._walk([]).find((x) => x._classes && x._classes().includes(n)); return e && !e.hidden ? e.textContent : null; };\n"
    "  const x = parseInt(b.style.left, 10); const y = parseInt(b.style.top, 10); const side = b.dataset.side;\n"
    "  const cut = (v) => parseInt(v, 10);\n"
    "  const tip = t.hidden ? null : (side === 'left' ? [x + 288, y + cut(t.style.top) + 1 + 6]\n"
    "    : side === 'right' ? [x, y + cut(t.style.top) + 1 + 6]\n"
    "    : side === 'above' ? [x + cut(t.style.left) + 1 + 6, y + 120] : [x + cut(t.style.left) + 1 + 6, y]);\n"
    "  return { in: b._classes().includes('apollo-orb-bubble-in'), what: tx('apollo-orb-bubble-what'), next: tx('apollo-orb-bubble-next'),\n"
    "    count: tx('apollo-orb-bubble-count'), at: [x, y], side, edges: t.dataset.edges, tip, label: b.getAttribute('aria-label') }; };\n"
    "const center = () => { const p = pos(); return [p[0] + 28, p[1] + 28]; };\n"
)

# Three stops: an approval on the deck, an offer only the pane shows, a board
# in the sidebar.
_STOPS = (
    "routes['GET /api/apollo/attention'] = () => [200, { total: 4, more: 1, stops: [\n"
    "  { kind: 'approval', anchor: { place: 'approval', id: 'ap1', task: 't1' }, title: 'Pick a plan',\n"
    "    what: 'The scout is waiting on your OK to run bash for “Pick a plan”.', expect: 'The run is paused until you allow or deny it.' },\n"
    "  { kind: 'offer', anchor: { place: 'offer', id: 'o1' }, title: 'git_push',\n"
    "    what: 'Apollo offers to stop asking before git_push for the repo.', expect: 'Say yes and Apollo stops asking for this kind of work. You can take it back.' },\n"
    "  { kind: 'board', anchor: { place: 'board', id: 'b1' }, title: 'Pantheon',\n"
    "    what: '1 card on Pantheon waits on you, 1 stalled.', expect: 'Open the board to nudge the stalled ones.' },\n"
    "] }];\n"
    "const deck = document.createElement('aside'); deck.className = 'apo-deck-needs';\n"
    "const ap = document.createElement('div'); ap.className = 'apo-need'; ap.dataset.taskId = 't1'; ap.dataset.approvalId = 'ap1';\n"
    "ap.getBoundingClientRect = () => ({ left: 960, top: 140, width: 300, height: 96 });\n"
    "deck.appendChild(ap); document.body.appendChild(deck);\n"
    "const side = document.createElement('div'); side.id = 'boards-side-list';\n"
    "const brow = document.createElement('button'); brow.className = 'list-item boards-side-row'; brow.dataset.board = 'b1';\n"
    "brow.getBoundingClientRect = () => ({ left: 12, top: 300, width: 220, height: 32 });\n"
    "side.appendChild(brow); document.body.appendChild(side);\n"
)


@pytest.fixture(scope="module")
def box(tmp_path_factory):
    return _make_sandbox(tmp_path_factory.mktemp("apolloorbtour"), TOUR, _SHIM, _STUBS)


def _case(box, script):
    return _run(box, _PREAMBLE, script + "\nO.setApolloChat(false);\n")


def _tip_on_orb(o):
    """The tail's tip is on the line from the bubble to the orb's centre: its
    centre along the edge is the orb's centre to the pixel."""
    s, c = o["shown"], o["center"]
    axis = 1 if s["side"] in ("left", "right") else 0
    assert s["tip"][axis] == c[axis], (s, c)


def test_asking_walks_the_person_through_each_stop_where_they_look(box):
    o = _case(box, _STOPS + """
        O.setOrbStill(true);
        O.setApolloChat(true);
        const home = pos();
        fire(window, 'pantheon:message-sent', { text: 'What’s demanding my attention the most right now..' });
        await settle(); await frames();
        const asked = sent.filter((s) => s.url.startsWith('/api/apollo/attention')).map((s) => s.url);
        const one = { shown: shown(), center: center(), orb: pos(), spot: [spot().style.width, spot().style.height, spot().hidden], pane: globalThis.paneOpened || 0 };
        press('next'); await settle(); await frames();
        const two = { shown: shown(), center: center(), orb: pos(), pane: globalThis.paneOpened || 0 };
        press('next'); await settle(); await frames();
        const three = { shown: shown(), center: center(), orb: pos() };
        press('back'); await settle(); await frames();
        const back = shown().count;
        press('next'); await settle(); await frames();
        press('next'); await settle(); await frames();
        out({ home, asked, one, two, three, back, after: { bubble: !!bubble(), orb: pos(), spot: spot().hidden } });
        O.setOrbStill(false);
    """)
    assert o["asked"] == ["/api/apollo/attention?space=top"]
    one, two, three = o["one"], o["two"], o["three"]
    # The deck's approval row, first: the orb left of it, the row outlined,
    # the pane left shut, the bubble left of the orb.
    assert one["pane"] == 0
    assert one["orb"] == [960 - 56 - 14, 140 + 48 - 28]
    assert one["spot"] == ["308px", "104px", False]
    s = one["shown"]
    assert s["in"] is True and s["count"] == "1 of 3" and s["side"] == "left" and s["edges"] == "top right"
    assert s["what"] == "The scout is waiting on your OK to run bash for “Pick a plan”."
    assert s["next"] == "The run is paused until you allow or deny it."
    assert s["label"] == "What needs you, 1 of 3"
    _tip_on_orb(one)
    # The offer is only in the pane: it opens, and the orb goes to its row.
    assert two["pane"] == 1
    assert two["orb"] == [860 - 56 - 14, 420 + 32 - 28]
    assert two["shown"]["count"] == "2 of 3"
    _tip_on_orb(two)
    # The board, in the sidebar at the left edge: the orb right of it, the
    # bubble on the far side, and the last stop says how many more there are.
    assert three["orb"] == [12 + 220 + 14, 300 + 16 - 28]
    assert three["shown"]["side"] == "right"
    assert three["shown"]["next"] == "Open the board to nudge the stalled ones. 1 more is waiting too."
    _tip_on_orb(three)
    assert o["back"] == "2 of 3"
    # Done: the bubble goes, the outline goes, the orb goes home.
    assert o["after"] == {"bubble": False, "orb": o["home"], "spot": True}


def test_only_words_that_ask_start_it_and_a_second_ask_is_the_same_one(box):
    o = _case(box, _STOPS + """
        O.setOrbStill(true);
        O.setApolloChat(true);
        fire(window, 'pantheon:message-sent', { text: 'My attention span is short today, summarise the PR' });
        await settle(); await frames();
        const other = { asked: sent.filter((s) => s.url.startsWith('/api/apollo/attention')).length, bubble: !!bubble() };
        fire(window, 'pantheon:message-sent', { text: 'what needs me?' });
        await settle();
        fire(document, 'pantheon:orb-show', { place: 'attention' });
        await settle(); await frames();
        out({ other, asked: sent.filter((s) => s.url.startsWith('/api/apollo/attention')).length,
              bubbles: document._walk([]).filter((n) => n._classes && n._classes().includes('apollo-orb-bubble')).length });
        O.setOrbStill(false);
    """)
    assert o["other"] == {"asked": 0, "bubble": False}
    assert o["asked"] == 1 and o["bubbles"] == 1


def test_apollos_answer_to_their_words_does_not_start_it_again(box):
    o = _case(box, _STOPS + """
        O.setOrbStill(true);
        O.setApolloChat(true);
        fire(window, 'pantheon:message-sent', { text: 'What needs my attention?' });
        await settle(); await frames();
        press('end'); await frames();
        // Apollo's reply comes after they closed it; then a later ask of
        // Apollo's own does start it.
        await new Promise((r) => setTimeout(r, 4100));
        fire(document, 'pantheon:orb-show', { place: 'attention' });
        await settle(); await frames();
        const answer = { asked: sent.filter((s) => s.url.startsWith('/api/apollo/attention')).length, bubble: !!bubble() };
        await new Promise((r) => setTimeout(r, 4100));
        fire(document, 'pantheon:orb-show', { place: 'attention' });
        await settle(); await frames();
        out({ answer, later: { asked: sent.filter((s) => s.url.startsWith('/api/apollo/attention')).length, bubble: !!bubble() } });
        O.setOrbStill(false);
    """)
    assert o == {"answer": {"asked": 1, "bubble": False}, "later": {"asked": 2, "bubble": True}}


def test_apollos_show_attention_starts_it_and_escape_ends_it(box):
    o = _case(box, _STOPS + """
        O.setOrbStill(true);
        O.setApolloChat(true);
        const home = pos();
        fire(document, 'pantheon:orb-show', { place: 'attention' });
        await settle(); await frames();
        const on = !!bubble();
        document.dispatchEvent({ type: 'keydown', key: 'Escape', preventDefault() {}, stopPropagation() {} });
        await frames();
        out({ on, off: !bubble(), back: pos(), home, spot: spot().hidden });
        O.setOrbStill(false);
    """)
    assert o == {"on": True, "off": True, "back": o["home"], "home": o["home"], "spot": True}


def test_the_model_pointing_elsewhere_takes_the_orb_over(box):
    o = _case(box, _STOPS + """
        const input = document.createElement('textarea'); input.id = 'message';
        input.getBoundingClientRect = () => ({ left: 300, top: 700, width: 600, height: 60 });
        document.body.appendChild(input);
        O.setOrbStill(true);
        O.setApolloChat(true);
        fire(window, 'pantheon:message-sent', { text: 'what should I focus on first' });
        await settle(); await frames();
        const on = !!bubble();
        await O.show({ place: 'chat_input', label: 'Type here' });
        await frames();
        out({ on, off: !bubble(), at: pos() });
        O.setOrbStill(false);
    """)
    assert o == {"on": True, "off": True, "at": [300 - 56 - 14, 700 + 30 - 28]}


def test_nothing_waiting_is_one_bubble_beside_the_orb_where_it_is(box):
    o = _case(box, """
        routes['GET /api/apollo/attention'] = () => [200, { stops: [], total: 0, more: 0,
          empty: { what: 'Nothing needs you right now.', expect: 'The orb turns amber when something does.' } }];
        O.setOrbStill(true);
        O.setApolloChat(true);
        const home = pos();
        fire(window, 'pantheon:message-sent', { text: 'Is anything waiting on me?' });
        await settle(); await frames();
        const s = shown();
        const buttons = bubble()._walk([]).filter((n) => n.tagName === 'BUTTON' && !n.hidden).map((n) => n.textContent);
        out({ s, center: center(), at: pos(), home, spot: spot().hidden, buttons });
        O.setOrbStill(false);
    """)
    s = o["s"]
    assert o["at"] == o["home"] and o["spot"] is True
    assert s["what"] == "Nothing needs you right now." and s["next"] == "The orb turns amber when something does."
    assert s["count"] is None and s["label"] == "What needs you"
    assert o["buttons"] == ["×", "Done"]
    assert s["side"] == "left"
    _tip_on_orb({"shown": s, "center": o["center"]})


def test_a_stop_not_on_the_page_keeps_its_words_beside_the_orb(box):
    o = _case(box, """
        routes['GET /api/apollo/attention'] = () => [200, { total: 1, more: 0, stops: [
          { kind: 'board', anchor: { place: 'board', id: 'gone' }, title: 'Old', what: '1 card on Old waits on you, 1 stalled.', expect: 'Open the board to nudge the stalled ones.' }] }];
        O.setOrbStill(true);
        O.setApolloChat(true);
        const home = pos();
        fire(window, 'pantheon:message-sent', { text: 'what needs my attention' });
        await settle(); await frames();
        out({ s: shown(), at: pos(), home, spot: spot().hidden });
        O.setOrbStill(false);
    """)
    assert o["at"] == o["home"] and o["spot"] is True
    assert o["s"]["what"] == "1 card on Old waits on you, 1 stalled."


def test_the_layout_keeps_its_promises_on_every_window(box):
    o = _case(box, """
        const bad = [];
        let checked = 0, fallbacks = 0, covered = 0;
        const sizes = [[320, 568], [360, 740], [390, 844], [768, 1024], [1024, 768], [1280, 800], [1440, 900], [1920, 1080]];
        const PAD = 8, S = 56, W = (vw) => Math.min(288, vw - 16), H = 132;
        for (const [vw, vh] of sizes) {
          for (const tw of [32, 120, 300, vw - 16]) for (const th of [24, 64, 200]) {
            for (let fx = 0; fx <= 1.0001; fx += 0.25) for (let fy = 0; fy <= 1.0001; fy += 0.25) {
              const t = { left: Math.round(8 + (vw - 16 - tw) * fx), top: Math.round(8 + (vh - 16 - th) * fy), width: tw, height: th };
              if (t.left + tw > vw || t.top + th > vh) continue;
              const w = W(vw);
              const lay = M.tourLayout(t, null, S, w, H, vw, vh, { corner: 19 });
              const b = lay.bubble, p = lay.orb;
              const keep = { l: t.left - PAD, t: t.top - PAD, r: t.left + tw + PAD, b: t.top + th + PAD };
              const hit = (x, y, w2, h2) => x < keep.r && x + w2 > keep.l && y < keep.b && y + h2 > keep.t;
              const inside = (x, y, w2, h2) => x >= 8 && y >= 8 && x + w2 <= vw - 8 && y + h2 <= vh - 8;
              const tag = JSON.stringify({ vw, vh, t, lay });
              if (!inside(b.x, b.y, w, H)) bad.push(['bubble out of window', tag]);
              if (!inside(p.x, p.y, S, S)) bad.push(['orb out of window', tag]);
              if (!b.fits) { fallbacks += 1; continue; }
              checked += 1;
              const cx = p.x + S / 2, cy = p.y + S / 2;
              // The tail's centre is the orb's centre along the edge, clear of the corners.
              const along = (b.side === 'left' || b.side === 'right') ? b.y + b.tail : b.x + b.tail;
              const want = (b.side === 'left' || b.side === 'right') ? cy : cx;
              if (along !== want) bad.push(['tail off the orb', tag]);
              const span = (b.side === 'left' || b.side === 'right') ? H : w;
              if (b.tail < 19 || b.tail > span - 19) bad.push(['tail in a corner', tag]);
              // The bubble's facing edge is the gap from the orb.
              const gap = { left: p.x - (b.x + w), right: b.x - (p.x + S), above: p.y - (b.y + H), below: b.y - (p.y + S) }[b.side];
              if (gap !== 10) bad.push(['gap is not 10', tag]);
              if (hit(p.x, p.y, S, S)) bad.push(['orb on the row', tag]);
              // The bubble may cover the row only when no side of it has room
              // for the orb and the bubble stacked away from it.
              const room = t.top - 14 - S - 10 - H >= 8 || t.top + th + 14 + S + 10 + H <= vh - 8
                || t.left - 14 - S - 10 - w >= 8 || t.left + tw + 14 + S + 10 + w <= vw - 8;
              if (hit(b.x, b.y, w, H)) { if (room) bad.push(['bubble on the row', tag]); else covered += 1; }
            }
          }
        }
        out({ bad: bad.slice(0, 5), n: bad.length, checked, fallbacks, covered });
    """)
    assert o["n"] == 0, o["bad"]
    assert o["checked"] > 1500
    # A row that fills a phone is the only time nothing fits whole, or the
    # bubble has to lie on it.
    assert o["fallbacks"] < o["checked"] / 10 and o["covered"] < o["checked"] / 50


def test_the_tail_css_puts_its_centre_on_the_edge_it_points_from(box):
    o = _case(box, """
        out(['left', 'right', 'above', 'below'].map((s) => M.tailCss(s, 60)).concat([M.tailCss('left', null), M.popOrigin('above', 40), M.popOrigin('none', null)]));
    """)
    assert o[0] == {"right": "-7px", "top": "53px", "edges": ["top", "right"]}
    assert o[1] == {"left": "-7px", "top": "53px", "edges": ["bottom", "left"]}
    assert o[2] == {"bottom": "-7px", "left": "53px", "edges": ["bottom", "right"]}
    assert o[3] == {"top": "-7px", "left": "53px", "edges": ["top", "left"]}
    assert o[4] is None and o[5] == "40px 100%" and o[6] == "50% 50%"


def test_the_words_that_ask_for_it(box):
    o = _case(box, """
        const yes = ['What’s demanding my attention the most right now..', 'what needs my attention?', 'What needs me',
          'Where should I look?', 'what should I focus on first', 'Is anything waiting on me?', "what's grabbing my attention"];
        const no = ['my attention span is short', 'what is the attention mechanism in a transformer',
          'fix the bug that needs my attention later', '', 'Write a long post: ' + 'what needs me '.repeat(12)];
        out({ yes: yes.map(M.asksForAttention), no: no.map(M.asksForAttention) });
    """)
    assert all(o["yes"]) and not any(o["no"])
