# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P27: live editing writes the file on its own only when autosave
after typing is on, Save and Ctrl+S write it, the unsaved mark covers what
the server holds and the file doesn't (`B2443`); every project opens with an
AGENTS.md and a notes.md kept out of git, and agents are told each turn to
read the notes first and keep them current (`B2444`)."""
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _fresh_docs():
    from src import code_live
    code_live._reset_for_tests()
    yield
    code_live._reset_for_tests()


class _Disk:
    """`client.read`/`client.write` over a dict, as the workstation answers."""

    def __init__(self, files):
        self.files = {k: v.encode() for k, v in files.items()}
        self.writes = []

    async def read(self, account, path, max_bytes=0):
        from src.workstation_client import WorkstationError
        if path not in self.files:
            raise WorkstationError("not_found", "no such file")
        return {"data": self.files[path], "truncated": False}

    async def write(self, account, path, data, make_dirs=False):
        self.files[path] = bytes(data)
        self.writes.append(path)
        return {"path": path}


def _type(at, text, length):
    return [{"clientID": "ea", "changes": [at, [0, text], length - at]}]


# ── B2443: autosave listens ─────────────────────────────────────────────────

def test_with_autosave_off_typing_stays_unsaved_until_save(monkeypatch):
    from src import code_live as LV
    monkeypatch.setattr(LV, "FLUSH_DELAY_S", 0.02)

    async def go():
        disk = _Disk({"/p/a.txt": "hello\n"})
        got = await LV.join(disk, "acct", "/p/a.txt", user="ann", name="ann", client_id="ea",
                            autosave=False)
        assert got["unsaved"] is False
        pushed = await LV.push("acct", "/p/a.txt", user="ann", client_id="ea", version=0,
                               updates=_type(5, "!", 6), autosave=False)
        assert pushed == {"ok": True, "version": 1, "unsaved": True}
        await asyncio.sleep(0.15)
        assert disk.files["/p/a.txt"] == b"hello\n" and disk.writes == []
        pulled = await LV.pull("acct", "/p/a.txt", user="ann", client_id="ea", version=1)
        assert pulled["unsaved"] is True and pulled["peers_sig"].endswith("u")
        saved = await LV.save("acct", "/p/a.txt", user="ann", client_id="ea")
        assert saved["unsaved"] is False and disk.files["/p/a.txt"] == b"hello!\n"
        pulled = await LV.pull("acct", "/p/a.txt", user="ann", client_id="ea", version=1)
        assert pulled["unsaved"] is False and pulled["peers_sig"].endswith("s")

    asyncio.run(go())


def test_with_autosave_after_typing_the_server_writes_it(monkeypatch):
    from src import code_live as LV
    monkeypatch.setattr(LV, "FLUSH_DELAY_S", 0.02)

    async def go():
        disk = _Disk({"/p/a.txt": "hello\n"})
        await LV.join(disk, "acct", "/p/a.txt", user="ann", name="ann", client_id="ea",
                      autosave=True)
        await LV.push("acct", "/p/a.txt", user="ann", client_id="ea", version=0,
                      updates=_type(5, "!", 6), autosave=True)
        for _ in range(50):
            if disk.writes:
                break
            await asyncio.sleep(0.02)
        assert disk.files["/p/a.txt"] == b"hello!\n"
        # Turning it off on the next push stops the next write.
        await LV.push("acct", "/p/a.txt", user="ann", client_id="ea", version=1,
                      updates=_type(6, "?", 7), autosave=False)
        await asyncio.sleep(0.15)
        assert disk.files["/p/a.txt"] == b"hello!\n"

    asyncio.run(go())


def test_dont_save_leaves_the_file_as_it_is(monkeypatch):
    from src import code_live as LV
    monkeypatch.setattr(LV, "FLUSH_DELAY_S", 0.02)

    async def go():
        disk = _Disk({"/p/a.txt": "hello\n", "/p/b.txt": "two\n"})
        await LV.join(disk, "acct", "/p/a.txt", user="ann", name="ann", client_id="ea", autosave=False)
        await LV.push("acct", "/p/a.txt", user="ann", client_id="ea", version=0,
                      updates=_type(5, "!", 6), autosave=False)
        await LV.leave("acct", "/p/a.txt", user="ann", client_id="ea", save=False)
        assert disk.files["/p/a.txt"] == b"hello\n" and LV.doc_for("acct", "/p/a.txt") is None
        # Without a word about saving, the last one out still writes it (as before).
        await LV.join(disk, "acct", "/p/b.txt", user="ann", name="ann", client_id="eb", autosave=False)
        await LV.push("acct", "/p/b.txt", user="ann", client_id="eb", version=0,
                      updates=[{"clientID": "eb", "changes": [3, [0, "!"], 1]}])
        await LV.leave("acct", "/p/b.txt", user="ann", client_id="eb")
        assert disk.files["/p/b.txt"] == b"two!\n"
        with pytest.raises(LV.LiveError):
            await LV.join(disk, "acct", "/p/b.txt", user="ann", name="ann", client_id="eb",
                          autosave="maybe")

    asyncio.run(go())


def test_the_routes_pass_the_choices_through():
    src = (ROOT / "routes" / "code_routes.py").read_text(encoding="utf-8")
    assert 'autosave=body.get("autosave")' in src
    assert 'save=body.get("save", True)' in src


_LIVE = r"""
import * as cm from './cm.js';
import { createLive } from './codeLive.js';
import { writeFileSync } from 'node:fs';

let onDisk = true;
const sent = [];
const log = [];
const server = async (path, init) => {
  const b = init.body;
  sent.push({ path, body: b });
  if (path.endsWith('/join')) return { text: 'hi\n', version: 0, peers: [], color: 0, unsaved: false };
  if (path.endsWith('/push')) {
    for (const u of b.updates) log.push({ ...u, who: 'ann' });
    onDisk = false;
    return { ok: true, version: log.length, unsaved: true };
  }
  if (path.endsWith('/save')) { onDisk = true; return { version: log.length, sha256: 'x', unsaved: false }; }
  if (path.endsWith('/pull')) {
    if (b.wait_ms) await new Promise((r) => setTimeout(r, 30));
    return { updates: log.slice(b.version), version: log.length, peers: [], peers_sig: 's', unsaved: !onDisk };
  }
  return { left: true };
};
const marks = [];
let auto = false;
const live = createLive({ cm, api: server, project: '/p', path: 'f.txt', clientId: 'ea',
  autosave: () => auto, onSaved: (u) => marks.push(u) });
await live.start();
const before = live.unsaved();
const st = cm.state.EditorState.create({ doc: 'hi\n' });
live.local(st.update({ changes: { from: 2, insert: '!' } }).changes);
const typed = live.unsaved();
await new Promise((r) => setTimeout(r, 120));
const afterPush = live.unsaved();
await live.save();
const afterSave = live.unsaved();
await live.leave({ save: false });
writeFileSync('out.json', JSON.stringify({ before, typed, afterPush, afterSave, marks,
  join: sent.find((s) => s.path.endsWith('/join')).body,
  push: sent.find((s) => s.path.endsWith('/push')).body,
  leave: sent.find((s) => s.path.endsWith('/leave')).body }));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_the_editor_knows_what_is_not_on_disk(tmp_path):
    shutil.copy(ROOT / "static" / "lib" / "codemirror" / "codemirror.min.js", tmp_path / "cm.js")
    shutil.copy(ROOT / "static" / "js" / "codeLive.js", tmp_path / "codeLive.js")
    (tmp_path / "run.mjs").write_text(_LIVE, encoding="utf-8")
    done = subprocess.run(["node", "run.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    out = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))
    assert out["before"] is False and out["typed"] is True
    assert out["afterPush"] is True and out["afterSave"] is False
    assert out["marks"][0] is True and out["marks"][-1] is False
    assert out["join"]["autosave"] is False and out["push"]["autosave"] is False
    assert out["leave"]["save"] is False


def test_the_window_shows_save_and_respects_dont_save():
    src = (ROOT / "static" / "js" / "codeWindow.js").read_text(encoding="utf-8")
    assert "return doc.live.unsaved();" in src
    assert "autosave: () => _settings.autosave === 'delay'" in src
    assert "doc.live.leave({ save: !doc.discard && _settings.autosave !== 'off' })" in src
    assert "if (got.button === 'drop') doc.discard = true;" in src
    assert src.count("if (got.button === 'drop') _discardAll();") == 2
    assert "'cde-tab-act cde-tab-save'" in src and "function _paintSave(btn, doc)" in src
    # A deleted file is never written back by its closing editor.
    assert "if (gone) gone.discard = true;" in src
    css = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
    assert ".cde-tab-save.is-dirty" in css


# ── B2444: every project keeps notes ────────────────────────────────────────

def test_a_project_gets_agents_md_and_notes_md_kept_out_of_git():
    from src import code_notes as CN

    async def go():
        disk = _Disk({"/p/x/.gitignore": "node_modules\n"})
        got = await CN.scaffold(disk, "acct", "/p/x")
        # `B2448`: the laws, the dev log and the idea handoff come with them.
        five = ["AGENTS.md", "notes.md", "LAWS.md", "DEVLOG.md", "IDEAS.md"]
        assert got == {"made": five, "ignored": five}
        assert disk.files["/p/x/AGENTS.md"].decode() == CN.AGENTS_TEMPLATE
        assert "## Handoff" in disk.files["/p/x/notes.md"].decode()
        ignore = disk.files["/p/x/.gitignore"].decode()
        assert ignore.startswith("node_modules\n") and ignore.endswith("AGENTS.md\nnotes.md\nLAWS.md\nDEVLOG.md\nIDEAS.md\n")
        # Again: nothing changes.
        before = dict(disk.files)
        assert await CN.scaffold(disk, "acct", "/p/x") == {"made": [], "ignored": []}
        assert disk.files == before

    asyncio.run(go())


def test_what_is_already_there_is_kept():
    from src import code_notes as CN

    async def go():
        disk = _Disk({"/p/y/CLAUDE.md": "mine\n", "/p/y/notes.md": "keep me\n",
                      "/p/y/LAWS.md": "law\n", "/p/y/DEVLOG.md": "log\n", "/p/y/IDEAS.md": "idea\n",
                      "/p/y/.gitignore": "/AGENTS.md\n!notes.md\nLAWS.md\nDEVLOG.md\n**/IDEAS.md\n"})
        got = await CN.scaffold(disk, "acct", "/p/y")
        assert got == {"made": [], "ignored": []}
        assert "/p/y/AGENTS.md" not in disk.files   # CLAUDE.md keeps its place
        assert disk.files["/p/y/notes.md"] == b"keep me\n" and disk.files["/p/y/LAWS.md"] == b"law\n"
        assert disk.writes == []
        fresh = _Disk({})
        got = await CN.scaffold(fresh, "acct", "/p/z")
        assert fresh.files["/p/z/.gitignore"].decode().splitlines()[-5:] == ["AGENTS.md", "notes.md", "LAWS.md", "DEVLOG.md", "IDEAS.md"]

    asyncio.run(go())
    assert CN.with_ignores("a", ["notes.md"]).startswith("a\n\n# ")


def test_agents_are_told_to_read_and_keep_the_notes():
    from src import code_rules as CR
    with_notes = CR.render([("/p/AGENTS.md", "rules")], notes=("/p/notes.md", "where we are"))
    assert CR.NOTES_RULE in with_notes and "### /p/notes.md\n\nwhere we are" in with_notes
    assert with_notes.index("### /p/AGENTS.md") < with_notes.index("### /p/notes.md")
    without = CR.render([("/p/AGENTS.md", "rules")])
    assert CR.NOTES_RULE not in without
    src = (ROOT / "src" / "code_rules.py").read_text(encoding="utf-8")
    assert "notes = await _notes_in_workstation(" in src and "_notes_on_host, workspace" in src


def test_the_project_asks_for_its_notes_as_it_opens():
    win = (ROOT / "static" / "js" / "codeWindow.js").read_text(encoding="utf-8")
    assert "_api('/api/code/project/notes', { method: 'POST', body: { project: path } })" in win
    routes = (ROOT / "routes" / "code_routes.py").read_text(encoding="utf-8")
    assert '@router.post("/project/notes")' in routes
    assert "That folder holds your projects; open one of them." in routes
    assert 'if name in _NOTES_SHOWN and full.rstrip("/") == place.root.rstrip("/"):' in routes
