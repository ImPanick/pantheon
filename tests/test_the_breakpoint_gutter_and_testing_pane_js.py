# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2327` (`code-ide` P7) — the breakpoint gutter (`static/js/codeEditor.js`)
and the Run and Debug and Testing panes' own logic (`static/js/codeDebug.js`),
driven under node against the real CodeMirror bundle. Pinned:

  * breakpoints set on a file sit on their lines, one a line, with their
    conditions and log messages; a line past the end is dropped;
  * they move with the lines they are on as the file is edited, and a line
    deleted takes its breakpoint with it;
  * the line the program stopped on is marked, follows edits, and clears;
  * the stop is said in words; the editor goes to the first frame in the
    project, not into a library;
  * tests are grouped runner → file, with the last results laid on them, and
    a result the listing did not have (a parametrized case) still shows;
  * a pytest test is debugged through debugpy running pytest on just it, a go
    test through Delve's test mode on its package; another runner's is not
    offered.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

SCRIPT = r"""
import * as cm from './cm.js';
import * as E from './codeEditor.js';
import * as D from './codeDebug.js';
const out = {};
const F = E.debugField(cm);
out.same = F === E.debugField(cm);
const doc = ['a', 'b', 'c', 'd', 'e', 'f'].join('\n');
let st = cm.state.EditorState.create({ doc, extensions: E.debugExtensions(cm, { toggle() {}, edit() {} }) });
st = st.update({ effects: F.setBreakpoints.of([
  { line: 5, logMessage: 'x={x}' }, { line: 2, condition: 'i > 3', verified: true },
  { line: 2 }, { line: 99 }, { line: 4, hitCondition: '3' }]) }).state;
out.set = E.breakpointsIn(cm, st);
// Two lines typed above line 2: every mark moves down by two.
st = st.update({ changes: { from: 0, insert: 'new1\nnew2\n' } }).state;
out.moved = E.breakpointsIn(cm, st);
// Line "d" (now 6) deleted with its newline: the breakpoint on it goes.
const l6 = st.doc.line(6);
st = st.update({ changes: { from: l6.from, to: l6.to + 1 } }).state;
out.deleted = E.breakpointsIn(cm, st);
// Line 4 ("b") joined onto line 3 by deleting the break between: one mark, on 3.
const l4 = st.doc.line(4);
const joined = st.update({ changes: { from: l4.from - 1, to: l4.from } }).state;
out.joined = E.breakpointsIn(cm, joined);
// The stop line.
st = st.update({ effects: F.setStop.of(3) }).state;
const stopAt = (s) => { const r = []; s.field(F.field).stopDeco.between(0, s.doc.length, (f) => { r.push(s.doc.lineAt(f).number); }); return r; };
out.stop = [st.field(F.field).stop, stopAt(st)];
st = st.update({ changes: { from: 0, insert: 'top\n' } }).state;
out.stopMoved = stopAt(st);
out.stopPastEnd = stopAt(st.update({ effects: F.setStop.of(500) }).state);
out.stopCleared = stopAt(st.update({ effects: F.setStop.of(null) }).state);
out.noField = E.breakpointsIn(cm, cm.state.EditorState.create({ doc: 'x' }));

out.plain = D.plainBreakpoint({ line: 3, condition: '', logMessage: 'hi', verified: true, id: 7 });
out.words = [
  D.stopWords({ status: 'stopped', stopped: { reason: 'breakpoint' } }, { path: 'app.py', line: 12 }),
  D.stopWords({ status: 'stopped', stopped: null }, null),
  D.stopWords({ status: 'running' }),
  D.stopWords({ status: 'starting' }),
  D.stopWords({ status: 'ended', exit_code: 1, why_ended: 'It crashed.' }),
  D.stopWords({ status: 'ended', exit_code: null }),
  D.stopWords(null),
];
out.frame = [
  D.pickFrame([{ name: 'lib', path: '/usr/lib/x.py', inside: false }, { name: 'mine', path: 'app.py', inside: true }]).name,
  D.pickFrame([{ name: 'only', path: null, inside: false }]).name,
  D.pickFrame([]),
];
const g = D.groupTests(
  [{ id: 'pytest:tests/a.py::t1', runner: 'pytest', name: 't1', file: 'tests/a.py' },
   { id: 'pytest:tests/b.py::t2', runner: 'pytest', name: 't2', file: 'tests/b.py' },
   { id: 'go:m/p::TestA', runner: 'go', name: 'TestA', file: 'm/p' }],
  [{ id: 'pytest:tests/a.py::t1', runner: 'pytest', status: 'failed', file: 'tests/a.py' },
   { id: 'pytest:tests/a.py::t3[2]', runner: 'pytest', name: 't3[2]', status: 'passed', file: 'tests/a.py', line: 9 }]);
out.groups = [...g].map(([runner, files]) => [runner, [...files].map(([f, ts]) => [f, ts.map((t) => [t.name, t.result ? t.result.status : null])])]);
out.cfg = [
  D.debugTestConfig({ id: 'pytest:tests/a.py::K::t[1]', runner: 'pytest', name: 'K › t[1]' }),
  D.debugTestConfig({ id: 'go:example.com/m/pkg::TestA', runner: 'go', name: 'TestA' }),
  D.debugTestConfig({ id: 'cargo:a::b', runner: 'cargo', name: 'a::b' }),
];
const ads = [{ name: 'debugpy', types: ['debugpy', 'python'], found: true },
  { name: 'gdb', types: ['gdb', 'cppdbg'], found: false }];
out.debuggers = [D.debuggerWords(ads, 'cppdbg'), D.debuggerWords(ads, 'python'),
  D.debuggerWords(ads, 'cobol'), D.debuggerWords(ads), D.debuggerWords([], 'gdb')];
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    d = tmp_path_factory.mktemp("code-debug")
    shutil.copy(ROOT / "static" / "js" / "codeEditor.js", d / "codeEditor.js")
    shutil.copy(ROOT / "static" / "js" / "codeFeel.js", d / "codeFeel.js")
    shutil.copy(ROOT / "static" / "js" / "codeDebug.js", d / "codeDebug.js")
    shutil.copy(ROOT / "static" / "lib" / "codemirror" / "codemirror.min.js", d / "cm.js")
    (d / "run.mjs").write_text(SCRIPT, encoding="utf-8")
    done = subprocess.run(["node", "run.mjs"], cwd=d, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_breakpoints_sit_on_their_lines_one_a_line(result):
    assert result["same"] is True
    assert result["set"] == [{"line": 2, "condition": "i > 3"}, {"line": 4, "hitCondition": "3"},
                             {"line": 5, "logMessage": "x={x}"}]
    assert result["noField"] == []


def test_breakpoints_move_with_their_lines_and_go_with_a_deleted_one(result):
    assert [b["line"] for b in result["moved"]] == [4, 6, 7]
    assert result["deleted"] == [{"line": 4, "condition": "i > 3"}, {"line": 6, "logMessage": "x={x}"}]
    assert result["joined"] == [{"line": 3, "condition": "i > 3"}, {"line": 5, "logMessage": "x={x}"}]


def test_the_stop_line_is_marked_follows_edits_and_clears(result):
    assert result["stop"] == [3, [3]]
    assert result["stopMoved"] == [4]
    assert result["stopPastEnd"] == [] and result["stopCleared"] == []


def test_the_stop_is_said_and_the_editor_goes_to_the_projects_frame(result):
    assert result["plain"] == {"line": 3, "logMessage": "hi"}
    assert result["words"] == ["Paused on breakpoint at app.py:12", "Paused on pause", "Running",
                               "Starting…", "Ended with exit code 1. It crashed.", "Ended.", ""]
    assert result["frame"] == ["mine", "only", None]


def test_tests_are_grouped_with_their_results(result):
    assert result["groups"] == [
        ["pytest", [["tests/a.py", [["t1", "failed"], ["t3[2]", "passed"]]], ["tests/b.py", [["t2", None]]]]],
        ["go", [["m/p", [["TestA", None]]]]],
    ]


def test_a_test_is_debugged_under_its_own_runner(result):
    py, go, cargo = result["cfg"]
    assert py["type"] == "debugpy" and py["module"] == "pytest" and py["args"][-1] == "tests/a.py::K::t[1]"
    assert go["type"] == "go" and go["mode"] == "test" and go["program"] == "example.com/m/pkg"
    assert go["args"] == ["-test.run", "^TestA$"]
    assert cargo is None


def test_a_missing_debugger_is_named_from_the_workstations_list(result):
    """`/api/code/dap/adapters` is what the pane asks when a configuration's
    debugger is missing or there is none: the words name the one it needs and
    the ones the workstation has."""
    need, have, unknown, every, none = result["debuggers"]
    assert need == "“cppdbg” runs under gdb, which is not installed in the workstation. The workstation has debugpy."
    assert have == "debugpy is installed for “python”."
    assert unknown.startswith("No debugger in Pantheon takes the type “cobol”.")
    assert every == "The workstation has debugpy. Not installed: gdb."
    assert none.endswith("The workstation has no debugger yet.")
    src = (ROOT / "static" / "js" / "codeDebug.js").read_text(encoding="utf-8")
    assert "/api/code/dap/adapters?project=" in src
