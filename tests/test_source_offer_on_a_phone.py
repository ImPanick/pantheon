# SPDX-License-Identifier: AGPL-3.0-or-later
"""The licence offer stays visible and separate from the chat on a phone."""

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
    const owner = { username:'framer', password:'Frame' + require('node:crypto').randomUUID() };
    const ctx = await browser.newContext({ viewport:{width:390, height:844}, hasTouch:true,
      isMobile:true, serviceWorkers:'block', reducedMotion:'reduce' });
    await ctx.route('**/*', r => new URL(r.request().url()).origin === base ? r.continue() : r.abort());
    assert.ok((await ctx.request.post(base + '/api/auth/setup', { data:owner })).ok());
    assert.ok((await ctx.request.post(base + '/api/auth/login', { data:owner })).ok());
    const p = await ctx.newPage();
    const errors = [];
    p.on('pageerror', err => errors.push(String(err)));
    await p.goto(base + '/', {waitUntil:'load'});
    await p.waitForFunction(() => window.__pantheonAppStarted === true);
    const a = p.locator('.pan-source-offer a');
    await a.waitFor();
    for (const [width,height] of [[390,844],[320,660],[768,1024]]) {
      await p.setViewportSize({width,height});
      await a.focus();
      const state = await a.evaluate(async n => {
        await new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)));
        const r = n.getBoundingClientRect();
        const points = [[r.left+4,r.top+4],[r.left+4,r.bottom-4],[r.right-4,r.top+4],
          [r.right-4,r.bottom-4],[r.x+r.width/2,r.y+r.height/2]];
        const bar = document.querySelector('.chat-input-bar').getBoundingClientRect();
        return {
          top:r.top, bottom:r.bottom, width:r.width, height:r.height, composer:bar.top,
          hits:points.every(([x,y]) => document.elementFromPoint(x,y) === n),
          focus:n.matches(':focus'), opacity:getComputedStyle(n).opacity,
        };
      });
      assert.ok(state.top >= 0 && state.bottom < state.composer, JSON.stringify(state));
      assert.ok(state.width >= 24 && state.height >= 24, JSON.stringify(state));
      assert.ok(state.focus && state.hits && state.opacity === '1', JSON.stringify(state));
    }
    const label = 'Source code for this Pantheon (AGPL-3.0-or-later). Built on Odysseus.';
    assert.equal(await a.getAttribute('aria-label'), label);
    assert.equal(await a.getAttribute('title'), label);
    assert.equal(await a.innerText(), 'Source');
    assert.ok(await a.evaluate(n => n.relList.contains('license') && n.relList.contains('noopener')));
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
"""


def test_source_offer_on_a_phone(app_url):  # noqa: F811
    p = subprocess.run(
        [NODE, "-", app_url], input=_SCRIPT, cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, timeout=180,
    )
    assert p.returncode == 0, p.stderr[-4000:]
