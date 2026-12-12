# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2539` — opening a file does not wait behind the files already open.

The owner, 2026-12-12: *"Opening files is taking a LONG time... Can we make it
quicker?"*

Measured on `d3f9ff99`. The server's half of an open is one request and one
workstation read: 8 ms warm here, 22 ms when the 30 s folder check is due
(four workstation calls), 109 ms the first time. The wait was in the browser.
Every open text file kept a live-editing pull waiting on the server for up to
20 s (`codeLive.js`, `PULL_WAIT_MS`), and a browser opens six connections to
one server (Pantheon serves HTTP/1.1). Twelve tabs come back with a project,
so the request for the next file opened queued until one of those pulls ended:
up to 20 s, and more with each tab open.

Now only a file on screen keeps a waiting pull; one in a tab behind asks
briefly every `HIDDEN_PULL_MS`, and a file put on screen asks at once.

Driven: the REAL `codeLive.js` on the real CodeMirror bundle, against a server
stand-in that gives out six connections as a browser does and holds a waiting
pull for `wait_ms / 100` (so 20 s reads as 200 ms). The same twelve files are
opened the old way (every one on screen, as before `setShown` existed) and the
new way (one on screen), then a file read is timed.
"""
from __future__ import annotations

import json
import pathlib
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]

_RUN = r"""
import * as cm from './cm.js';
import { createLive, HIDDEN_PULL_MS } from './codeLive.js';
import { writeFileSync } from 'node:fs';

const SLOTS = 6;            // a browser's connections to one server
let busy = 0;
const queue = [];
const slot = () => (busy < SLOTS ? (busy += 1, Promise.resolve()) : new Promise((r) => queue.push(r)));
const free = () => { const n = queue.shift(); if (n) n(); else busy -= 1; };
let waitingPulls = 0;
let hiddenPulls = 0;

async function server(path, init = {}) {
  await slot();
  try {
    const b = init.body || {};
    if (path.endsWith('/join')) return { text: 'x\n', version: 0, peers: [], color: 0 };
    if (path.endsWith('/pull')) {
      if (!b.wait_ms) { hiddenPulls += 1; return { updates: [], version: 0, peers: [], peers_sig: '' }; }
      waitingPulls += 1;
      try {
        await new Promise((done, fail) => {
          const t = setTimeout(done, b.wait_ms / 100);
          if (init.signal) init.signal.addEventListener('abort', () => {
            clearTimeout(t);
            const e = new Error('aborted'); e.name = 'AbortError'; fail(e);
          });
        });
      } finally { waitingPulls -= 1; }
      return { updates: [], version: 0, peers: [], peers_sig: '' };
    }
    return { text: 'the file' };   // GET /api/code/file
  } finally { free(); }
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function openTwelve(oldWay) {
  const lives = [];
  for (let i = 0; i < 12; i += 1) {
    const live = createLive({ cm, api: server, project: '/p', path: `f${i}.txt`,
      ...(oldWay ? {} : { shown: i === 11 }) });
    await live.start();
    lives.push(live);
  }
  await sleep(30);
  const pulls = waitingPulls;
  const t = performance.now();
  await server('/api/code/file');
  const read = performance.now() - t;
  return { lives, pulls, read };
}

const out = {};
const before = await openTwelve(true);
out.before = { pulls: before.pulls, read: before.read };
before.lives.forEach((l) => l.stop());
await sleep(250);

const after = await openTwelve(false);
out.after = { pulls: after.pulls, read: after.read };
// Putting a file on screen starts its waiting pull at once; taking it off
// lets go of the connection at once.
const shownAt = performance.now();
after.lives[3].setShown(true);
await sleep(20);
out.onScreen = { pulls: waitingPulls, ms: performance.now() - shownAt };
after.lives[3].setShown(false);
after.lives[11].setShown(false);
await sleep(20);
out.offScreen = waitingPulls;
out.hiddenAsked = hiddenPulls > 0;
out.hiddenEvery = HIDDEN_PULL_MS;
after.lives.forEach((l) => l.stop());
writeFileSync('out.json', JSON.stringify(out));
process.exit(0);
"""


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    if not shutil.which("node"):
        pytest.skip("node binary not on PATH")
    d = tmp_path_factory.mktemp("open")
    shutil.copy(ROOT / "static" / "lib" / "codemirror" / "codemirror.min.js", d / "cm.js")
    shutil.copy(ROOT / "static" / "js" / "codeLive.js", d / "codeLive.js")
    (d / "run.mjs").write_text(_RUN, encoding="utf-8")
    done = subprocess.run(["node", "run.mjs"], cwd=d, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    return json.loads((d / "out.json").read_text())


def test_twelve_waiting_pulls_held_every_connection_before(result):
    # The old way: all six connections waiting, so the read waited for a pull.
    assert result["before"]["pulls"] == 6
    assert result["before"]["read"] >= 150, result["before"]


def test_one_waiting_pull_leaves_room_for_the_read(result):
    assert result["after"]["pulls"] == 1
    assert result["after"]["read"] < 50, result["after"]


def test_a_file_put_on_screen_waits_on_the_server_and_one_taken_off_lets_go(result):
    assert result["onScreen"]["pulls"] == 2
    assert result["offScreen"] == 0
    assert result["hiddenAsked"] is True
    assert 1000 <= result["hiddenEvery"] <= 10000


def test_the_window_tells_each_file_whether_it_is_on_screen():
    src = (ROOT / "static" / "js" / "codeWindow.js").read_text(encoding="utf-8")
    sync = src[src.index("function _syncShown()"):]
    sync = sync[:sync.index("\n}\n")]
    assert "doc.live.setShown(on.has(doc.path))" in sync
    assert "g.active" in sync
    # Called wherever what is on screen changes.
    for fn in ("function _show(", "function _join(", "async function _closeTab("):
        body = src[src.index(fn):]
        body = body[:body.index("\n}\n")]
        assert "_syncShown();" in body, fn
    assert "shown: _groups.some((g) => g.active === doc.path)" in src
