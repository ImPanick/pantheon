# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B3023` — opening one window from another leaves the tab alive, with the new
window on top.

Three modules watch the class and style of the windows and write to them. Two of
those writes answered themselves:

  * `backStack.js` marks the opener `back-opener`, and added the class again at
    every reconcile. Adding a class that is there is still a change, it watches
    for changes, and each one asks for another reconcile: the page never got
    another turn. The Workbench from Tasks, Settings or Email did it.
  * `ui.js` raises a window whose class or style changed. The mark on the opener
    raised the opener over the window opened from it; and two windows that
    changed in one step raised each other for ever.

Driven: the real `backStack.js` in the back-stack sandbox, and the real raising
block of `ui.js` over windows whose writes reach a watcher as a browser's do, a
batch at a time. A loop is cut at 200 turns, so it reads as a number.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from test_a_dimmed_opener_is_off_the_keyboard_too_js import _case, box  # noqa: E402,F401  (fixture)

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")


def test_the_opener_is_marked_once_however_often_the_stack_is_read(box):  # noqa: F811
    o = _case(box, """
        const el = document.getElementById('settings-modal');
        let writes = 0;
        const add = el.classList.add.bind(el.classList);
        el.classList.add = (...n) => { if (n.includes('back-opener')) writes += 1; return add(...n); };
        up('settings-modal'); await step();
        B.noteOpener('workbench-modal', 'settings-modal');
        up('workbench-modal'); await step();
        B.noteOpener('workbench-modal', 'settings-modal'); await step();
        B.noteOpener('workbench-modal', 'settings-modal'); await step();
        const held = el.classList.contains('back-opener');
        down('workbench-modal'); await step();
        out({ writes, held, after: el.classList.contains('back-opener') });
    """)
    assert o == {"writes": 1, "held": True, "after": False}


def _raising():
    src = (ROOT / "static/js/ui.js").read_text(encoding="utf-8")
    block = re.search(r"  let _zCounter = 1000;.*?document\.querySelectorAll\('\.modal'\)\.forEach\(_promote\);", src, re.S)
    assert block, "the raising block of ui.js moved"
    return block.group(0)


_PAGE = r"""
const { nextToolWindowZ, topToolWindowZ, toolWindowZ } = await import(process.argv[1]);
let watcher = null; let waiting = []; let due = false; let turns = 0;
// A batch reaches the watcher once, in a microtask, as the browser hands it over.
const tell = (target) => { waiting.push({ type: 'attributes', target }); if (due) return; due = true;
  queueMicrotask(() => { due = false; const batch = waiting; waiting = [];
    if (batch.length && ++turns <= 200) watcher.cb(batch, watcher); }); };
globalThis.MutationObserver = class { constructor(cb) { this.cb = cb; watcher = this; } observe() {} takeRecords() { const r = waiting; waiting = []; return r; } };
const win = (id) => {
  const names = new Set(['modal', 'hidden']); let z = '';
  const w = { id, nodeType: 1,
    classList: { contains: (n) => names.has(n), add: (n) => { names.add(n); tell(w); }, remove: (n) => { names.delete(n); tell(w); } },
    style: { setProperty: (k, v) => { z = v; tell(w); }, getPropertyValue: () => z, getPropertyPriority: () => (z ? 'important' : '') } };
  return w;
};
const tasks = win('tasks'); const bench = win('bench');
globalThis.getComputedStyle = (w) => ({ display: w.classList.contains('hidden') ? 'none' : 'flex', visibility: 'visible', zIndex: '250' });
globalThis.document = { body: {}, querySelectorAll: () => [tasks, bench] };
const settle = () => new Promise((r) => setTimeout(r, 5));
const zs = () => ({ tasks: toolWindowZ(tasks), bench: toolWindowZ(bench), turns });
"""


def _raise(tail):
    got = subprocess.run(["node", "--input-type=module", "-e", _PAGE + _raising() + "\n" + tail,
                          (ROOT / "static/js/toolWindowZOrder.js").as_uri()],
                         cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert got.returncode == 0, got.stderr
    return json.loads(got.stdout)


def test_the_window_just_opened_stays_over_the_one_it_was_opened_from():
    o = _raise("""
        tasks.classList.remove('hidden'); await settle();
        bench.classList.remove('hidden'); await settle();
        tasks.classList.add('back-opener'); await settle();
        const open = zs();
        bench.classList.add('hidden'); tasks.classList.remove('back-opener'); await settle();
        console.log(JSON.stringify({ open, after: zs() }));
    """)
    assert o["open"]["bench"] > o["open"]["tasks"]
    assert o["after"]["tasks"] >= o["open"]["tasks"]
    assert o["after"]["turns"] < 20


def test_two_windows_that_change_in_one_step_settle():
    o = _raise("""
        tasks.classList.remove('hidden'); bench.classList.remove('hidden'); await settle();
        console.log(JSON.stringify(zs()));
    """)
    assert o["turns"] < 10, o
    assert o["bench"] > o["tasks"]
