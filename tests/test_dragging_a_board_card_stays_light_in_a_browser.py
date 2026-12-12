# SPDX-License-Identifier: AGPL-3.0-or-later
"""Dragging a card on a board costs next to nothing until the slot changes.

The owner, 2026-12-11: "Clicking and dragging a card on the Kanban lags the
system IMMENSELY. Check performance and lets get that lifted."

Measured before the fix, in headless Chromium with GPU compositing
(SwiftShader), a board of five columns and 125 cards, 300 pointer moves:
every dragover moved the drop line (a DOM change, even onto the same slot),
read every card's box (a forced layout) and toggled the column's highlight,
while the lamps' painted glow and the cards' transitions kept running. The
paint step that follows each dragover grew to 22 s in all, 93 ms a move, 85
long tasks. Chrome waits on the page's answer to each dragover before the drag
moves on, so the whole drag crawled.

Now (`boardsView.js:wireDrop`, `cockpit.css` under `.bd-view.is-dragging`):
  * a column reads its cards' boxes once a drag, not once a move;
  * the slot is worked out once a frame, and the drop line moves only when the
    slot is a different one;
  * while the drag lasts, the lamps and busy rings pause and the other cards
    and the columns do not ease; the dragged card keeps its tilt;
  * a drop still lands where the line showed, and the move the server is sent
    names the same neighbour.

Driven here with a real headless Chromium through Playwright, against the real
`boardsView.js` and `cockpit.css` with the Boards API answered by the page.
Skipped, with the reason, where node, the `playwright` package or its Chromium
is not installed.
"""
from __future__ import annotations

import functools
import http.server
import json
import subprocess
import threading
from pathlib import Path

import pytest

from test_the_command_palette_in_a_browser import NODE, _SKIP  # noqa: E402

pytestmark = pytest.mark.skipif(NODE is None, reason=_SKIP or "")

ROOT = Path(__file__).resolve().parents[1]

# One board: five columns of 25 cards, some held by working goals (a pulsing
# lamp and a turning ring), checklists, labels and every priority.
PAGE = """<!DOCTYPE html>
<html lang="en" class="cockpit boards-paged" style="--bg:#0d1117;--panel:#161b22;--fg:#e6edf3;--accent:#7aa2f7">
<head><meta charset="utf-8">
<link rel="stylesheet" href="/static/style.css">
<link rel="stylesheet" href="/static/cockpit.css">
</head><body>
<div id="ck-field" aria-hidden="true"><span></span><span></span><span></span><span></span></div>
<div style="display:flex;height:100vh"><div id="chat-container"></div></div>
<script>
const KINDS = ['inbox', 'ready', 'in_progress', 'review', 'done'];
const cols = KINDS.map((k, i) => ({ id: 'col' + i, kind: k, name: k, wip_limit: 0 }));
const cards = []; let n = 1;
for (const c of cols) for (let j = 0; j < 25; j++) {
  const st = ['working', 'waiting', 'needs_you', 'done', ''][(n + j) % 5];
  cards.push({ id: 'c' + n, number: n, ref: 'PAN-' + n, title: 'Card ' + n + ' with a title long enough to wrap onto a second line',
    column_id: c.id, column: c.kind, rank: j, priority: ['none', 'low', 'medium', 'high', 'urgent'][j % 5], kind: 'task',
    labels: ['ui', 'perf'].slice(0, j % 3), acceptance: [{ text: 'a', done: true }, { text: 'b', done: false }],
    goal: st ? { state: st, lead_agent: 'Hermes', steps: [{ text: 'x', done: true }, { text: 'y', done: false }] } : null,
    updated_at: '2026-12-11T00:00:00Z', created_at: '2026-12-11T00:00:00Z' });
  n++;
}
const view = { id: 'b1', key: 'PAN', name: 'Pantheon', role: 'owner', owner: 'me', autopilot: 'off', seq: 1, columns: cols, cards };
window.__moves = [];
window.fetch = (url, opts = {}) => {
  const u = String(url);
  const ok = (d) => Promise.resolve(new Response(JSON.stringify(d), { status: 200, headers: { 'Content-Type': 'application/json' } }));
  if (u.includes('/watch')) return new Promise((res, rej) => { if (opts.signal) opts.signal.addEventListener('abort', () => rej(new DOMException('a', 'AbortError'))); });
  if (u.endsWith('/move')) { window.__moves.push({ url: u, body: JSON.parse(opts.body) }); return ok({ ok: true }); }
  if (u.split('?')[0] === '/api/boards') return ok({ boards: [{ id: 'b1', key: 'PAN', name: 'Pantheon' }] });
  if (u.split('?')[0] === '/api/boards/b1') return ok(view);
  return ok({});
};
</script>
<script type="module">
import { createBoardsPage } from '/static/js/boardsPage.js';
const p = createBoardsPage({ loadView: () => import('/static/js/boardsView.js') });
await p.show({ board: 'b1' });
window.__ready = true;
</script></body></html>
"""

DRIVER = r"""
const { chromium } = require('playwright');
(async () => {
  // the full Chromium the skip check found, not the headless shell
  const browser = await chromium.launch({ executablePath: chromium.executablePath(), args: ['--no-sandbox'] });
  const page = await browser.newPage({ viewport: { width: 1600, height: 950 } });
  const errors = [];
  page.on('pageerror', (e) => errors.push(e.message));
  await page.goto(process.argv[2] + '/harness.html');
  await page.waitForFunction(() => window.__ready && document.querySelectorAll('.bd-card').length === 125);
  await page.evaluate(() => {
    window.__boxes = 0;
    const real = Element.prototype.getBoundingClientRect;
    Element.prototype.getBoundingClientRect = function () { if (window.__counting) window.__boxes++; return real.call(this); };
    window.__lines = 0;
    new MutationObserver((ms) => {
      for (const m of ms) for (const a of [...m.addedNodes]) if (a.classList && a.classList.contains('bd-drop')) window.__lines++;
    }).observe(document.body, { childList: true, subtree: true });
  });
  const lane = (k) => page.locator(`.bd-lane[data-kind="${k}"] .bd-cards`);
  const src = await page.locator('.bd-lane[data-kind="inbox"] .bd-card').nth(1).boundingBox();
  const to = await lane('review').boundingBox();
  await page.mouse.move(src.x + 40, src.y + 20);
  await page.evaluate(() => { window.__counting = true; });
  await page.mouse.down();
  // 200 moves inside the inbox, up and down over its first few cards
  for (let i = 0; i < 200; i++) await page.mouse.move(src.x + 60 + (i % 7), src.y + 20 + (i % 40) * 4);
  const during = await page.evaluate(() => {
    const lamp = document.querySelector('.bd-lamp.is-working .bd-lamp-dot');
    const other = document.querySelector('.bd-card:not(.is-dragging)');
    return { lamp: getComputedStyle(lamp).animationPlayState, other: getComputedStyle(other).transitionDuration,
             dragged: getComputedStyle(document.querySelector('.bd-card.is-dragging')).transitionDuration };
  });
  const inbox = await page.evaluate(() => ({ boxes: window.__boxes, lines: window.__lines }));
  // over to Review, then rest above its third card and drop there
  const third = await page.locator('.bd-lane[data-kind="review"] .bd-card').nth(2).boundingBox();
  await page.mouse.move(to.x + to.width / 2, to.y + 30, { steps: 20 });
  for (let i = 0; i < 30; i++) await page.mouse.move(third.x + 50 + (i % 3), third.y + 4);
  await page.waitForTimeout(100);
  const shown = await page.evaluate(() => {
    const line = document.querySelector('.bd-lane[data-kind="review"] .bd-drop');
    const next = line && line.nextElementSibling;
    return next && next.dataset ? next.dataset.cardId : null;
  });
  await page.mouse.up();
  await page.waitForFunction(() => window.__moves.length === 1);
  await page.waitForTimeout(100);
  const after = await page.evaluate(() => ({
    moves: window.__moves,
    lamp: getComputedStyle(document.querySelector('.bd-lamp.is-working .bd-lamp-dot')).animationPlayState,
    lines: document.querySelectorAll('.bd-drop').length,
  }));
  console.log(JSON.stringify({ errors, during, inbox, shown, after }));
  await browser.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("boards-drag")
    (tmp / "harness.html").write_text(PAGE, encoding="utf-8")
    (tmp / "static").symlink_to(ROOT / "static", target_is_directory=True)
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(tmp))
    handler.log_message = lambda *a, **k: None
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    script = tmp / "drive.cjs"
    script.write_text(DRIVER, encoding="utf-8")
    try:
        proc = subprocess.run([NODE, str(script), f"http://127.0.0.1:{server.server_address[1]}"],
                              capture_output=True, text=True, timeout=240)
    finally:
        server.shutdown()
    assert proc.returncode == 0, proc.stderr[-3000:]
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_the_page_raises_nothing(result):
    assert result["errors"] == []


def test_a_column_reads_its_card_boxes_once_a_drag_not_once_a_move(result):
    # 200 moves over the inbox's 24 other cards: one read of each card's box.
    # The old handler read them all again on each dragover (280 in this run).
    assert result["inbox"]["boxes"] <= 30, result["inbox"]


def test_the_drop_line_moves_only_when_the_slot_changes(result):
    # The pointer crosses a handful of slots; the old handler re-inserted the
    # line on each dragover (140 in this run).
    assert result["inbox"]["lines"] <= 12, result["inbox"]


def test_lamps_pause_and_other_cards_hold_still_while_a_card_is_dragged(result):
    d = result["during"]
    assert d["lamp"] == "paused"
    assert d["other"] in ("0s", "0s, 0s, 0s")
    assert d["dragged"] != "0s", "the dragged card keeps its tilt's easing"


def test_a_drop_lands_where_the_line_showed_and_the_board_moves_again(result):
    a = result["after"]
    assert result["shown"], "the line stood above a card in Review"
    assert len(a["moves"]) == 1
    body = a["moves"][0]["body"]
    assert body["column"] == "col3"
    assert body.get("before") == result["shown"]
    assert a["lamp"] == "running"
    assert a["lines"] == 0
