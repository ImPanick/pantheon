# SPDX-License-Identifier: AGPL-3.0-or-later
"""The last two CSS pixels must not keep scrolling after the reply is still."""

from pathlib import Path
import subprocess

import pytest

from test_the_command_palette_in_a_browser import NODE, _SKIP, app_url  # noqa: F401

pytestmark = pytest.mark.skipif(NODE is None, reason=_SKIP or "")


_SCRIPT = r"""
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const base = process.argv[2];
(async () => {
  const browser = await chromium.launch();
  try {
    const ctx = await browser.newContext({ serviceWorkers:'block', reducedMotion:'no-preference' });
    await ctx.route('**/*', r => new URL(r.request().url()).origin === base ? r.continue() : r.abort());
    const p = await ctx.newPage();
    const errors = [];
    p.on('pageerror', e => errors.push(String(e)));
    await p.goto(base + '/login');
    const result = await p.evaluate(async () => {
      const { scrollHistory, setAutoScroll } = await import('/static/js/ui.js');
      const box = document.body.appendChild(document.createElement('div'));
      box.id = 'chat-history';
      // Isolate the overflow geometry from the login shell's flex sizing.
      box.style.cssText = 'position:fixed; top:0; left:0; width:320px; height:170px; overflow-y:scroll; scroll-behavior:auto; display:block';
      const row = box.appendChild(document.createElement('div'));
      row.style.cssText = 'height:850px; flex:none';
      const end = box.scrollHeight - box.clientHeight;
      const next = window.requestAnimationFrame.bind(window);
      let steps = 0;
      window.requestAnimationFrame = fn => {
        if (fn.name === '_smoothScrollStep') steps++;
        return next(fn);
      };
      const tick = () => new Promise(resolve => next(resolve));
      box.scrollTop = end - 2;
      setAutoScroll(true);
      scrollHistory();
      for (let j = 0; j < 8; j++) await tick();
      const landed = box.scrollTop;
      const arrivals = steps;
      await new Promise(resolve => setTimeout(resolve, 540));
      box.scrollTop = end - 330;
      scrollHistory();
      await tick();
      await tick();
      const history = box.scrollTop;
      await new Promise(resolve => setTimeout(resolve, 540));
      setAutoScroll(false);
      box.scrollTop = end - 16;
      scrollHistory();
      await tick();
      const paused = box.scrollTop;
      setAutoScroll(true);
      return { end, landed, arrivals, history, paused };
    });
    assert.ok(result.end > 330, JSON.stringify(result));
    assert.equal(result.landed, result.end, JSON.stringify(result));
    assert.ok(result.arrivals > 0 && result.arrivals <= 3);
    assert.equal(result.history, result.end - 330);
    assert.equal(result.paused, result.end - 16);
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
"""


def test_chat_scroll_settles(app_url):  # noqa: F811
    result = subprocess.run(
        [NODE, "-", app_url], input=_SCRIPT, cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stderr[-4000:]
