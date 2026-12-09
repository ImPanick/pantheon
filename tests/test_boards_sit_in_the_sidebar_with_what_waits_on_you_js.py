# SPDX-License-Identifier: AGPL-3.0-or-later
"""Boards in the sidebar, with what waits on the person (`B2465`, "Add both").

The owner asked for Boards out of the Tools and easy to reach on the left, then
said "Add both": his boards listed in a sidebar section of their own, each with
its Needs-you count, and that count on the Boards icon of the rail.

These pin, in `static/js/boardsSidebar.js` run under node with a small stand-in
DOM (no jsdom in this repo): the numbers (open boards only, the total, 99+), the
rows a reading draws and what pressing one opens, the count beside the title and
on `#rail-boards` coming and going with the total, the open board marked, a
refusal standing the section down, and the change event a board view sends
reading the counts again. Then the markup, the wiring and the switch.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "static" / "js"

needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

# A stand-in DOM: just what boardsSidebar.js touches.
FAKE_DOM = r"""
class El {
  constructor(tag) { this.tagName = tag.toUpperCase(); this.children = []; this.attrs = {}; this.dataset = {};
    this.style = {}; this.className = ''; this._text = ''; this.title = ''; this.parent = null; this.on = {};
    const self = this;
    this.classList = {
      add: (...c) => { const s = new Set(self.className.split(' ').filter(Boolean)); c.forEach((x) => s.add(x)); self.className = [...s].join(' '); },
      remove: (...c) => { self.className = self.className.split(' ').filter((x) => x && !c.includes(x)).join(' '); },
      contains: (c) => self.className.split(' ').includes(c),
    };
  }
  set textContent(v) { this._text = String(v); this.children = []; }
  get textContent() { return this._text + this.children.map((c) => c.textContent).join(''); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  removeAttribute(k) { delete this.attrs[k]; }
  appendChild(c) { c.parent = this; this.children.push(c); return c; }
  append(...cs) { cs.forEach((c) => this.appendChild(c)); }
  replaceChildren(...cs) { this.children = []; this._text = ''; cs.forEach((c) => this.appendChild(c)); }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter((c) => c !== this); this.parent = null; }
  addEventListener(t, f) { (this.on[t] = this.on[t] || []).push(f); }
  click() { (this.on.click || []).forEach((f) => f({})); }
  _all() { return this.children.flatMap((c) => [c, ...c._all()]); }
  querySelectorAll(sel) { const c = sel.replace(/^\./, ''); return this._all().filter((e) => e.classList.contains(c)); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
}
const ids = {};
const mk = (tag, id) => { const e = new El(tag); ids[id] = e; return e; };
mk('div', 'boards-side-list'); mk('span', 'boards-needs-dot').style.display = 'none'; mk('button', 'rail-boards');
const docOn = {};
const doc = {
  visibilityState: 'visible',
  createElement: (t) => new El(t),
  getElementById: (id) => ids[id] || null,
  addEventListener: (t, f) => { (docOn[t] = docOn[t] || []).push(f); },
  fire: (t) => (docOn[t] || []).forEach((f) => f({})),
};
const winOn = {};
const win = {
  location: { hash: '' },
  addEventListener: (t, f) => { (winOn[t] = winOn[t] || []).push(f); },
  fire: (t) => (winOn[t] || []).forEach((f) => f({})),
  setInterval: () => 7, clearInterval: () => {},
};
"""


def _run(body: str):
    script = (FAKE_DOM + "import * as S from './static/js/boardsSidebar.js';\n"
              "const out = await (async () => {" + body + "})();\n"
              "console.log(JSON.stringify(out));")
    got = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT,
                         capture_output=True, text=True, timeout=60)
    assert got.returncode == 0, got.stderr
    return json.loads(got.stdout)


BOARDS = [
    {"id": "b1", "key": "PAN", "name": "Pantheon", "needs_you": 2},
    {"id": "b2", "key": "OPS", "name": "Ops", "needs_you": 0},
    {"id": "b3", "key": "OLD", "name": "Old", "needs_you": 5, "archived": True},
]


@needs_node
def test_the_numbers_count_open_boards_only_and_fit_a_badge():
    got = _run(f"const L = {json.dumps(BOARDS)};"
               "return [S.sideBoards(L).map((b) => b.key), S.needsTotal(L), S.countText(140), S.countText(3),"
               " S.needsWords(1), S.needsWords(2, 'Boards'),"
               " S.isOpenBoard(L[0], '#/boards/pan'), S.isOpenBoard(L[0], '#/boards/b1/PAN-3'),"
               " S.isOpenBoard(L[1], '#/boards/PAN'), S.isOpenBoard(L[0], '#/code')];")
    assert got == [["PAN", "OPS"], 2, "99+", "3", "1 card needs you", "Boards, 2 cards need you",
                   True, True, False, False]


@needs_node
def test_a_reading_draws_each_board_its_count_and_the_two_totals_and_a_row_opens_its_board():
    got = _run(f"const opened = []; const L = {json.dumps(BOARDS)};"
               "const side = S.createBoardsSidebar({ doc, win, api: async () => ({ boards: L }), open: (b) => opened.push(b && b.key) });"
               "await side.refresh();"
               "const box = ids['boards-side-list']; const rows = box.querySelectorAll('.boards-side-row');"
               "rows[0].click();"
               "const rail = ids['rail-boards']; const dot = ids['boards-needs-dot'];"
               "return { rows: rows.map((r) => [r.querySelector('.boards-side-key').textContent,"
               "  r.querySelector('.boards-side-name').textContent, r.querySelector('.boards-side-count')?.textContent || '',"
               "  r.classList.contains('waits'), r.getAttribute('aria-label')]),"
               " opened, dot: [dot.style.display, dot.textContent, dot.classList.contains('has-count'), dot.getAttribute('aria-label')],"
               " rail: [rail.querySelector('.rail-count').textContent, rail.getAttribute('aria-label')] };")
    assert got["rows"] == [
        ["PAN", "Pantheon", "2", True, "Pantheon, 2 cards need you"],
        ["OPS", "Ops", "", False, "Open Ops"],
    ]
    assert got["opened"] == ["PAN"]
    assert got["dot"] == ["", "2", True, "2 cards need you"]
    assert got["rail"] == ["2", "Boards, 2 cards need you"]


@needs_node
def test_the_counts_go_when_nothing_waits_and_no_boards_offers_the_first_one():
    got = _run("const opened = []; let L = [{ id: 'b1', key: 'PAN', name: 'Pantheon', needs_you: 4 }];"
               "const side = S.createBoardsSidebar({ doc, win, api: async () => ({ boards: L }), open: (b) => opened.push(b) });"
               "await side.refresh(); const before = ids['rail-boards'].querySelector('.rail-count')?.textContent;"
               "L = [{ id: 'b1', key: 'PAN', name: 'Pantheon', needs_you: 0 }]; await side.refresh();"
               "const after = [ids['boards-needs-dot'].style.display, ids['rail-boards'].querySelector('.rail-count'),"
               " ids['rail-boards'].getAttribute('aria-label')];"
               "L = []; await side.refresh(); const box = ids['boards-side-list'];"
               "const first = box.querySelector('.boards-side-new'); first.click();"
               "return [before, after, first.textContent, opened];")
    assert got == ["4", ["none", None, "Boards"], "Make your first board", [None]]


@needs_node
def test_the_open_board_is_marked_and_follows_the_address():
    got = _run(f"const L = {json.dumps(BOARDS)};"
               "win.location.hash = '#/boards/OPS';"
               "const side = S.createBoardsSidebar({ doc, win, api: async () => ({ boards: L }), open: () => {} });"
               "await side.refresh();"
               "const cur = () => ids['boards-side-list'].querySelectorAll('.boards-side-row').map((r) => r.getAttribute('aria-current'));"
               "const a = cur(); win.location.hash = '#/boards/PAN'; side.paint(L); return [a, cur()];")
    assert got == [[None, "page"], ["page", None]]


@needs_node
def test_a_refusal_stands_the_section_down_and_a_board_change_reads_again():
    got = _run("let calls = 0;"
               "const refused = S.createBoardsSidebar({ doc, win, api: async () => { calls += 1; throw Object.assign(new Error('no'), { status: 403 }); }, open: () => {} });"
               "await refused.refresh(); await refused.refresh();"
               "let reads = 0;"
               "const live = S.createBoardsSidebar({ doc, win, api: async () => { reads += 1; return { boards: [] }; }, open: () => {} });"
               "live.start(); await new Promise((r) => setTimeout(r, 0));"
               "doc.fire('pantheon:boards-changed'); await new Promise((r) => setTimeout(r, 0));"
               "win.location.hash = '#/boards/PAN'; win.fire('hashchange'); await new Promise((r) => setTimeout(r, 0));"
               "return [calls, reads];")
    assert got == [1, 3]


def test_the_board_view_says_when_a_board_changed():
    view = (JS / "boardsView.js").read_text()
    side = (JS / "boardsSidebar.js").read_text()
    assert "new CustomEvent('pantheon:boards-changed'" in view
    assert "export const CHANGED_EVENT = 'pantheon:boards-changed'" in side


def test_boards_is_a_sidebar_section_above_the_chats_and_out_of_the_tools():
    html = (ROOT / "static" / "index.html").read_text()
    sec = html.split('<div class="section" id="boards-section" data-title-opens="1">')[1].split('<div class="section" id="sessions-section">')[0]
    assert 'class="section-title" id="tool-boards-btn"' in sec
    assert 'id="boards-needs-dot" class="sidebar-notif-dot"' in sec
    assert 'id="boards-side-list" role="list"' in sec
    tools = html.split('<div class="section" id="tools-section">')[1].split('<div class="section"')[0]
    assert "tool-boards-btn" not in tools
    # the Customize UI switch, now that Boards is a section
    assert html.count('data-ui-key="tool-boards"') == 1
    assert html.index('data-ui-key="tool-boards"') < html.index('data-ui-key="sessions-section"')


def test_the_title_opens_boards_and_the_chevron_folds_the_list():
    mgmt = (JS / "section-management.js").read_text()
    assert "section.dataset.titleOpens ? null" in mgmt
    app = (ROOT / "static" / "app.js").read_text()
    assert "toolBoardsBtn.addEventListener('click', () => _openBoards())" in app
    assert "m.mountBoardsSidebar({ open: _openBoards })" in app
    assert "p.go({ board: board ? board.key : '' })" in app


def test_the_section_and_the_rail_count_are_themed():
    style = (ROOT / "static" / "style.css").read_text()
    cockpit = (ROOT / "static" / "cockpit.css").read_text()
    for rule in (".boards-side-key", ".boards-side-count", ".icon-rail-btn .rail-count",
                 "#boards-needs-dot.sidebar-notif-dot.has-count"):
        assert rule in style and rule in cockpit, rule
    assert 'html.cockpit .sidebar .boards-side-row[aria-current="page"]' in cockpit
