# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P4 (`B2323`) — the Code chat's reasoning
(`static/js/codeChatModel.js`) against the real CodeMirror 6 bundle's diff
(`@codemirror/merge`'s `Chunk.build`).

Driven under node, not read. What is pinned, and why each is a defect if it
breaks:

  * `@path#L10-40` is read the way a person writes it — a range given
    backwards, `#L7` for one line, a path with an escaped space — and an
    e-mail address, an absolute path or one that climbs out (`..`) is not a
    reference: the agent is sent lines of the open project and nothing else;
  * the lines a reference sends are the ones it names, numbered as the file
    numbers them, cut at the bound with the cut said, and fenced so a file's
    own backticks cannot end the block;
  * "ask about the selection" writes the reference the parser reads back,
    a space or a backslash in a file name included;
  * `!command` goes to the terminal, `!!` is a message starting with `!`,
    `/btw` is a side question, `/undo` and `/redo` are commands;
  * the review pane's hunk decisions: undoing a hunk puts back exactly the
    text it replaced and nothing else, undoing every hunk gives back the
    file as it was, keeping every hunk gives the agent's file;
  * the chat's message numbers are the person's messages counted from 1, as
    the checkpoint marks number them, with a hidden compaction row left out;
  * a revert's cut names the message by its distance from the newest, the
    way the truncate route counts.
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
import * as M from './codeChatModel.js';
const out = {};
out.refs = M.parseRefs('see @src/app.py#L40-10, @README.md and mail me@x.com (@a/b.js#L7) @../up @/etc/passwd @my\\ notes.txt#L2-L3.');
out.selRef = M.selectionRef('my notes.txt', 9, 3);
out.selBack = M.parseRefs(out.selRef)[0];
out.odd = M.selectionRef('a\\b c\\.txt', 2, 2);
out.oddBack = M.parseRefs(`see ${out.odd} now`)[0];
out.refAt = [M.refAt('look @src/ap', 12), M.refAt('a@b', 3), M.refAt('(@x', 3)];
const file = Array.from({ length: 900 }, (_, i) => `line ${i + 1}`).join('\n') + '\n';
out.snip = M.snippet({ path: 'a.py', start: 3, end: 5 }, file);
out.cut = M.snippet({ path: 'a.py', start: 10, end: 900 }, file);
out.fence = M.snippet({ path: 'x.md', start: null, end: null }, 'a ``` b\n');
out.with = M.withReferences('why?  ', ['B1', '', 'B2']);
out.intents = ['!ls -la', '!!wow', '! ', '/btw what is x', '/undo', '/REDO', 'plain'].map(M.intentOf);
const T = (s) => cm.state.Text.of(s.split('\n'));
const before = 'def f():\n    return 1\n\nx = 1\ny = 2\n';
const after = 'def f():\n    return 2\n\nx = 1\ny = 3\nz = 4\n';
const chunks = cm.merge.Chunk.build(T(before), T(after));
out.n = chunks.length;
out.keepAll = M.applyDecisions(before, after, chunks, new Set());
out.undoFirst = M.applyDecisions(before, after, chunks, new Set([0]));
out.undoSecond = M.applyDecisions(before, after, chunks, new Set([1]));
out.undoAll = M.applyDecisions(before, after, chunks, new Set(chunks.map((_, i) => i)));
const b2 = 'a\nb', a2 = 'a\nc\nd';
out.noNewline = M.applyDecisions(b2, a2, cm.merge.Chunk.build(T(b2), T(a2)), new Set([0]));
out.turns = M.turnsOf([
  { role: 'user', content: 'one' }, { role: 'assistant', content: 'ok' },
  { role: 'user', content: 'summary', metadata: { hidden: true } },
  { role: 'tool', content: 'x' }, { role: 'user', content: [{ text: 'two' }] },
]);
out.cut2 = M.cutBefore(2, 5, 'hello');
out.mark = M.markFor([{ when: 'after', message: '' }, { when: 'message', message: '3', id: 'c' }, { when: 'message', message: '2', id: 'b' }], 2);
out.tool = [M.toolLine({ type: 'tool_start', tool: 'bash', command: 'ls\nmore' }),
  M.toolLine({ type: 'tool_output', tool: 'bash', exit_code: 2 }), M.toolLine({ type: 'delta' })];
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    d = tmp_path_factory.mktemp("code-chat")
    shutil.copy(ROOT / "static" / "js" / "codeChatModel.js", d / "codeChatModel.js")
    shutil.copy(ROOT / "static" / "lib" / "codemirror" / "codemirror.min.js", d / "cm.js")
    (d / "run.mjs").write_text(SCRIPT, encoding="utf-8")
    done = subprocess.run(["node", "run.mjs"], cwd=d, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_references_are_read_as_written_and_only_inside_the_project(result):
    refs = [(r["path"], r["start"], r["end"]) for r in result["refs"]]
    assert refs == [("src/app.py", 10, 40), ("README.md", None, None), ("a/b.js", 7, 7),
                    ("my notes.txt", 2, 3)]
    assert result["selRef"] == "@my\\ notes.txt#L3-9"
    back = result["selBack"]
    assert (back["path"], back["start"], back["end"]) == ("my notes.txt", 3, 9)
    # A backslash in a name is escaped as a space is, so it reads back whole.
    assert result["odd"] == "@a\\\\b\\ c\\\\.txt#L2"
    assert result["oddBack"]["path"] == "a\\b c\\.txt" and result["oddBack"]["start"] == 2
    assert result["refAt"][0] == {"from": 5, "to": 12, "query": "src/ap"}
    assert result["refAt"][1] is None
    assert result["refAt"][2]["query"] == "x"


def test_a_reference_sends_the_lines_it_names_and_no_more(result):
    snip = result["snip"]
    assert snip["start"] == 3 and snip["end"] == 5 and not snip["cut"]
    assert snip["block"] == "a.py, lines 3-5 of 900:\n```python\nline 3\nline 4\nline 5\n```"
    cut = result["cut"]
    assert cut["cut"] and cut["end"] - cut["start"] + 1 == 400
    assert "cut at 400 lines" in cut["block"]
    assert cut["start"] == 10 and cut["end"] == 409
    assert "line 10\n" in cut["block"] and "line 409\n" in cut["block"] and "line 410" not in cut["block"]
    assert result["fence"]["block"].startswith("x.md (1 lines):\n````markdown\n")
    assert result["with"] == "why?\n\nReferenced from the open project:\n\nB1\n\nB2"


def test_what_a_typed_message_is(result):
    assert result["intents"] == [
        {"kind": "shell", "command": "ls -la"}, {"kind": "message", "text": "!wow"},
        {"kind": "message", "text": "! "}, {"kind": "side", "text": "what is x"},
        {"kind": "undo"}, {"kind": "redo"}, {"kind": "message", "text": "plain"}]


def test_an_undone_hunk_puts_back_exactly_what_it_replaced(result):
    assert result["n"] == 2
    assert result["keepAll"] == "def f():\n    return 2\n\nx = 1\ny = 3\nz = 4\n"
    assert result["undoFirst"] == "def f():\n    return 1\n\nx = 1\ny = 3\nz = 4\n"
    assert result["undoSecond"] == "def f():\n    return 2\n\nx = 1\ny = 2\n"
    assert result["undoAll"] == "def f():\n    return 1\n\nx = 1\ny = 2\n"
    assert result["noNewline"] == "a\nb"


def test_messages_are_numbered_as_the_checkpoints_number_them(result):
    assert [(t["role"], t["text"], t["n"]) for t in result["turns"]] == [
        ("user", "one", 1), ("assistant", "ok", 0), ("user", "two", 2)]
    assert result["cut2"] == {"from_user_message": {"index_from_end": 3, "text": "hello"}}
    assert result["mark"]["id"] == "b"
    start, out, none = result["tool"]
    assert start["text"] == "bash: ls" and start["state"] == "running"
    assert out["state"] == "failed" and none is None
