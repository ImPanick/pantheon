# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2521` (`code-ide` P31) — Tab jumps to the next place an edit is needed.

  * after the person renames a word, the next place the old name is still
    used is marked; Tab moves the cursor there, Tab again makes the change and
    marks the next, so a rename is Tab, Tab, Tab, with no model at all;
  * a word only partly matching (`counter` for `count`) is not touched;
  * the person's own typing drops the mark; Escape drops it;
  * a completion still comes first: Tab with ghost text puts the ghost in;
  * the model is asked only when nothing here fits, sent numbered lines and the
    person's last edits, and its answer counts only if the text it names is on
    the line it names, in the window sent.
"""
from __future__ import annotations

import asyncio
import json
import pathlib
import shutil
import subprocess

import pytest

from src import code_assist as CA

ROOT = pathlib.Path(__file__).resolve().parents[1]

_EDITOR = r"""
import * as cm from './cm.js';
import * as CC from './codeComplete.js';
import { writeFileSync } from 'node:fs';
const out = {};
const k = CC.kit(cm);
const doc = 'let count = 0;\ncount += 1;\nlet counter = 2;\nlog(count);\n';
let state = cm.state.EditorState.create({ doc, selection: { anchor: 9 }, extensions: [k.extension] });
// The person renames `count` on line 1, key by key: select it, type "total".
state = state.update({ selection: { anchor: 4, head: 9 } }).state;
let at = 4;
for (const ch of 'total') {
  const sel = state.selection.main;
  state = state.update({ changes: { from: sel.from, to: sel.to, insert: ch }, selection: { anchor: sel.from + 1 },
    userEvent: 'input.type' }).state;
}
out.edits = CC.editsNow(state, state.field(k.edits));
let j = CC.renameJump(state, state.field(k.edits));
out.first = j && { text: state.sliceDoc(j.from, j.to), line: state.doc.lineAt(j.from).number, insert: j.insert };
state = state.update({ effects: k.setJump.of(j) }).state;
// Tab, away from it: the cursor moves there, and the mark stays.
let spec = CC.jumpSpec(cm, state);
out.moveEvent = spec.userEvent;
state = state.update(spec).state;
out.movedTo = state.selection.main.head === j.from && !!CC.jumpAt(cm, state);
// Tab, at it: the change is made, as the person's own.
spec = CC.jumpSpec(cm, state);
out.makeEvent = spec.userEvent;
state = state.update(spec).state;
out.afterOne = state.doc.toString();
// And the next is marked in the same step: `counter` is not touched, the last `count` is.
j = CC.jumpAt(cm, state);
out.second = j && { text: state.sliceDoc(j.from, j.to), line: state.doc.lineAt(j.from).number };
state = state.update(CC.jumpSpec(cm, state)).state;
state = state.update(CC.jumpSpec(cm, state)).state;
out.markGone = CC.jumpAt(cm, state) === null;
out.afterAll = state.doc.toString();
out.none = CC.renameJump(state, state.field(k.edits));
// Typing drops a mark; Escape's field effect drops it too.
let s2 = cm.state.EditorState.create({ doc: 'a b a', selection: { anchor: 0 }, extensions: [k.extension] });
s2 = s2.update({ effects: k.setJump.of({ from: 4, to: 5, insert: 'c', why: 'rename' }) }).state;
out.typedDrops = CC.jumpAt(cm, s2.update({ changes: { from: 0, insert: 'x' }, userEvent: 'input.type' }).state);
// A remote change elsewhere keeps it, moved with the text.
const rem = s2.update({ changes: { from: 0, insert: 'zz' }, annotations: [cm.state.Transaction.remote.of(true)] }).state;
out.remoteMoves = CC.jumpAt(cm, rem);
// A ghost comes first: Tab puts the ghost in when both are there.
let s3 = s2.update({ effects: k.setGhost.of({ pos: 0, text: 'G' }) }).state;
out.ghostFirst = (CC.acceptSpec(cm, s3) || CC.jumpSpec(cm, s3)).userEvent;
// A new word typed from nothing is not a rename.
let s4 = cm.state.EditorState.create({ doc: 'x = 1\nfoo\n', selection: { anchor: 10 }, extensions: [k.extension] });
for (const ch of 'bar ') {
  const h = s4.selection.main.head;
  s4 = s4.update({ changes: { from: h, insert: ch }, selection: { anchor: h + 1 }, userEvent: 'input.type' }).state;
}
out.newWord = CC.renameJump(s4, s4.field(k.edits));
// The model's answer, held to the window sent.
let s5 = cm.state.EditorState.create({ doc: 'a\nb(1)\nc(1)\nd\n', selection: { anchor: 2 }, extensions: [k.extension] });
const ctx = CC.nextContext(s5, []);
out.ctx = { first: ctx.first, cursor: ctx.cursor, lines: ctx.lines };
const ok = CC.jumpFromAnswer(s5, ctx, { line: 3, find: '1', replace: '2' });
out.ok = ok && { text: s5.sliceDoc(ok.from, ok.to), insert: ok.insert, line: s5.doc.lineAt(ok.from).number };
out.bad = [
  CC.jumpFromAnswer(s5, ctx, { line: 3, find: 'zzz', replace: '2' }),
  CC.jumpFromAnswer(s5, ctx, { line: 99, find: '1', replace: '2' }),
  CC.jumpFromAnswer(s5, ctx, { line: 3, find: '1', replace: '1' }),
  CC.jumpFromAnswer(s5, ctx, { line: '3', find: '1', replace: '2' }),
  CC.jumpFromAnswer(s5, ctx, {}),
  CC.jumpFromAnswer(s5, ctx, null),
];
writeFileSync('out.json', JSON.stringify(out));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_a_rename_is_tab_tab_tab(tmp_path):
    shutil.copy(ROOT / "static" / "lib" / "codemirror" / "codemirror.min.js", tmp_path / "cm.js")
    shutil.copy(ROOT / "static" / "js" / "codeComplete.js", tmp_path / "codeComplete.js")
    (tmp_path / "run.mjs").write_text(_EDITOR, encoding="utf-8")
    done = subprocess.run(["node", "run.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    out = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))
    assert out["edits"] == [{"was": "count", "now": "total", "line": 1}]
    assert out["first"] == {"text": "count", "line": 2, "insert": "total"}
    assert out["moveEvent"] == "select.jump" and out["movedTo"] is True
    assert out["makeEvent"] == "input.jump" and out["markGone"] is True
    assert out["afterOne"] == "let total = 0;\ntotal += 1;\nlet counter = 2;\nlog(count);\n"
    assert out["second"] == {"text": "count", "line": 4}
    assert out["afterAll"] == "let total = 0;\ntotal += 1;\nlet counter = 2;\nlog(total);\n"
    assert out["none"] is None
    assert out["typedDrops"] is None
    assert out["remoteMoves"] == {"from": 6, "to": 7, "insert": "c", "why": "rename"}
    assert out["ghostFirst"] == "input.complete"
    assert out["newWord"] is None
    assert out["ctx"] == {"first": 1, "cursor": 2, "lines": ["a", "b(1)", "c(1)", "d", ""]}
    assert out["ok"] == {"text": "1", "insert": "2", "line": 3}
    assert out["bad"] == [None] * 6


# ── the model's side ─────────────────────────────────────────────────────────

@pytest.fixture
def model(monkeypatch):
    sent, answers = [], []

    async def fake(url, mid, headers, messages, *, max_tokens, timeout):
        sent.append(messages)
        return answers.pop(0)
    monkeypatch.setattr(CA, "_call", fake)
    monkeypatch.setattr(CA, "resolve", lambda owner, ep, mid: ("http://127.0.0.1:1/v1/chat/completions", mid, {}))
    monkeypatch.setattr(CA, "spend_check", lambda owner, url: None)
    monkeypatch.setattr(CA, "charge", lambda owner, url, tokens: 0)
    monkeypatch.setattr(CA, "default_pick", lambda: ("", ""))
    return type("M", (), {"sent": sent, "answers": answers})


def _next(**kw):
    args = {"endpoint_id": "e", "model": "coder", "path": "app.py",
            "lines": ["x = f(1)", "y = f(1)", "z = 3"], "first": 10, "cursor": 10,
            "edits": [{"was": "g", "now": "f", "line": 10}]}
    args.update(kw)
    return asyncio.run(CA.next_edit("ann", **args))


def test_the_model_is_sent_numbered_lines_and_the_edits(model):
    model.answers.append('Sure: {"line": 11, "find": "f(1)", "replace": "f(2)"}')
    got = _next()
    assert got["jump"] == {"line": 11, "find": "f(1)", "replace": "f(2)"}
    text = model.sent[0][1]["content"]
    assert "   11| y = f(1)" in text and "“g” became “f”" in text and "cursor is on line 10" in text


@pytest.mark.parametrize("answer", [
    "{}", "nothing", '{"line": 12, "find": "f(1)", "replace": "f(2)"}',
    '{"line": 99, "find": "x", "replace": "y"}', '{"line": 11, "find": "y", "replace": "y"}',
    '{"line": "11", "find": "y", "replace": "w"}', '[1, 2]',
])
def test_an_answer_that_does_not_hold_is_no_jump(model, answer):
    model.answers.append(answer)
    assert _next()["jump"] is None


def test_off_until_a_model_is_picked_and_what_is_sent_is_held(model):
    with pytest.raises(CA.AssistError) as e:
        _next(endpoint_id="", model="")
    assert e.value.status == 409
    for bad in ({"lines": []}, {"lines": ["a"] * 100}, {"lines": [1]}, {"cursor": 50},
                {"first": 0}, {"edits": "x"}, {"edits": [{"was": 1}]}):
        with pytest.raises(CA.AssistError):
            _next(**bad)
    assert model.sent == []


def test_the_window_wires_it():
    src = (ROOT / "static" / "js" / "codeWindow.js").read_text(encoding="utf-8")
    for needle in ("askNext: (ctx, signal) => _nextAsk(doc, ctx, signal),",
                   "nextEnabled: () => !!(_project && _settings.tab_complete),",
                   "'/api/code/next_edit'", "announceJump: (line, text) =>"):
        assert needle in src, needle
    comp = (ROOT / "static" / "js" / "codeComplete.js").read_text(encoding="utf-8")
    assert "acceptSpec(cm, view.state) || jumpSpec(cm, view.state)" in comp
    css = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
    for cls in (".cde-jump-old {", ".cde-jump-new {", ".cde-jump-hint {"):
        assert cls in css
    routes = (ROOT / "routes" / "code_routes.py").read_text(encoding="utf-8")
    assert '@router.post("/next_edit")' in routes
