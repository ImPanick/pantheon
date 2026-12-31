# SPDX-License-Identifier: AGPL-3.0-or-later
"""The live mobile notice, the complete chat header and the next action fit together."""
from pathlib import Path
import subprocess

import pytest

from test_the_command_palette_in_a_browser import NODE, _SKIP, app_url  # noqa: F401

pytestmark = pytest.mark.skipif(NODE is None, reason=_SKIP or "")

_SCRIPT = r"""
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const base = process.argv[2];
(async () => {
  const browser = await chromium.launch();
  try {
    const auth = {username:'archer', password:'Test' + require('node:crypto').randomUUID()};
    const ctx = await browser.newContext({viewport:{width:390,height:844}, hasTouch:true,
      isMobile:true, serviceWorkers:'block', reducedMotion:'reduce'});
    await ctx.route('**/*', r => new URL(r.request().url()).origin === base ? r.continue() : r.abort());
    await ctx.addInitScript(() => {
      localStorage.setItem('pantheon-ui-visibility', JSON.stringify({'first-run-tours':false}));
      localStorage.setItem('pantheon-hint-drag-to-snap-seen','1');
    });
    assert.ok((await ctx.request.post(base + '/api/auth/setup', {data:auth})).ok());
    assert.ok((await ctx.request.post(base + '/api/auth/login', {data:auth})).ok());
    const p = await ctx.newPage(), errors = [];
    p.on('pageerror', e => errors.push(String(e)));
    await p.goto(base + '/');
    await p.waitForFunction(() => window.__pantheonAppStarted === true);
    const notice = p.locator('#toast.show');
    const enter = p.locator('#pan-mode-switch [data-mode=apollo]');
    const leave = p.locator('#pan-mode-switch [data-mode=chat]');
    const fresh = p.locator('#apollo-new-btn');
    const read = () => p.evaluate(async () => {
      await new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)));
      const bar = document.querySelector('.chat-top-bar').getBoundingClientRect();
      const n = document.querySelector('#toast'), t = n.getBoundingClientRect();
      const covered = [];
      for (const el of document.querySelectorAll('.chat-top-bar button,#hamburger-btn,.pan-source-offer a')) {
        const r = el.getBoundingClientRect();
        if (r.width && r.height && n.contains(document.elementFromPoint(
          r.left + r.width / 2, r.top + r.height / 2))) covered.push(el.id || el.dataset.mode || el.tagName);
      }
      const buttons = [...n.querySelectorAll('button')].map(button => {
        const r = button.getBoundingClientRect();
        return r.height >= 44 && r.width >= 44 &&
          button.contains(document.elementFromPoint(r.left+r.width/2, r.top+r.height/2));
      });
      const b = document.querySelector('.apo-newgoal-b');
      const next = b?.getBoundingClientRect();
      return {buttons, visible:n.classList.contains('show'), covered, bar:bar.bottom, top:t.top, bottom:t.bottom,
        composer:document.querySelector('.chat-input-bar').getBoundingClientRect().top,
        margin:parseFloat(getComputedStyle(document.querySelector('.chat-top-bar')).marginBottom),
        fits:t.left >= 0 && t.right <= innerWidth && t.bottom <= innerHeight,
        action:!!next && !!next.width && b.contains(document.elementFromPoint(next.x+next.width/2, next.y+next.height/2)),
        width:innerWidth, focus:document.activeElement.id};
    });
    const check = async () => {
      const s = await read();
      assert.ok(s.visible && s.fits && s.top >= s.bar && s.bottom < s.composer && !s.covered.length, JSON.stringify(s));
      assert.ok(s.buttons.length && s.buttons.every(Boolean),JSON.stringify(s));
      return s;
    };
    for (const [width,height] of [[320,660],[390,844]]) {
      await p.setViewportSize({width,height});
      await enter.tap();
      await fresh.waitFor();
      await p.locator('.apo-newgoal-b').waitFor();
      await fresh.press('Enter');
      await notice.filter({hasText:'already empty'}).waitFor({timeout:6000});
      const shown = await check();
      assert.equal(shown.width,width);
      assert.equal(shown.focus,'apollo-new-btn');
      assert.ok(shown.action,JSON.stringify(shown));
      await notice.waitFor({state:'hidden',timeout:5000});
      assert.equal((await read()).margin,0);
      // A persistent, actionable notice must stay operable while switching back.
      await p.evaluate(async () => {
        const ui = await import('/static/js/ui.js');
        window.undoCount = 0;
        ui.showToast('The gallery item has been moved to the other collection.',
          {duration:15000, action:'Undo', onAction:() => window.undoCount++});
      });
      assert.equal((await check()).buttons.length,2);
      await p.setViewportSize(width === 320 ? {width:390,height:844} : {width:320,height:660});
      await check();
      await p.setViewportSize({width,height});
      await check();
      await leave.tap({timeout:2000});
      await fresh.waitFor({state:'hidden'});
      await check();
      await notice.getByRole('button',{name:'Undo'}).tap({timeout:3000});
      assert.equal(await p.evaluate(() => window.undoCount),1);
      await p.evaluate(async () => (await import('/static/js/ui.js')).showError('Unable to open the gallery.'));
      await check();
      await notice.getByRole('button',{name:'Dismiss'}).tap();
      await notice.waitFor({state:'hidden'});
      assert.equal((await read()).margin,0);
    }
    assert.deepEqual(errors,[]);
  } finally {await browser.close();}
})().catch(e => {console.error(e);process.exitCode=1;});
"""


def test_notice_keeps_the_header_clear(app_url):  # noqa: F811
    result = subprocess.run(
        [NODE, "-", app_url], cwd=Path(__file__).resolve().parents[1], input=_SCRIPT, text=True,
        capture_output=True, timeout=180,
    )
    assert result.returncode == 0, result.stderr[-4000:]
