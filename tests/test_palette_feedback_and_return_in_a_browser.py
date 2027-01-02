# SPDX-License-Identifier: AGPL-3.0-or-later
"""Use the palette and nested composer menu while an answer is outstanding."""

import os
from pathlib import Path
import subprocess

import pytest

from test_the_command_palette_in_a_browser import NODE, _SKIP, app_url  # noqa: F401

if NODE is None and os.environ.get("PANTHEON_REQUIRE_BROWSER") == "1":
    raise RuntimeError(_SKIP)

pytestmark = pytest.mark.skipif(NODE is None, reason=_SKIP or "")

_SCRIPT = r"""
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const base = process.argv[2];
(async () => {
  const browser = await chromium.launch();
  const errors = [];
  const user = {username:'findstudio',password:require('node:crypto').randomUUID()+'Az7'};
  try {
    for (const phone of [true, false]) {
      const c = await browser.newContext({
        viewport:phone ? {width:320,height:660} : {width:1440,height:900},
        hasTouch:phone, isMobile:phone, colorScheme:phone ? 'light' : 'dark', serviceWorkers:'block'
      });
      await c.route('**/*', r => new URL(r.request().url()).origin === base ? r.continue() : r.abort());
      await c.addInitScript(() => {
        if (window === window.top) localStorage.setItem('pantheon-ui-visibility',JSON.stringify({'first-run-tours':false}));
      });
      if (phone) assert.ok((await c.request.post(base+'/api/auth/setup',{data:user})).ok());
      assert.ok((await c.request.post(base+'/api/auth/login',{data:{...user,remember:true}})).ok());
      const p = await c.newPage();
      p.on('pageerror',e=>errors.push(e.message));
      const at = s=>p.locator(s), key = k=>p.keyboard.press(k);
      const focus = () => p.evaluate(()=>document.activeElement.id);
      const box = at('#search-input'), status = at('#search-status');
      const active = () => at('#search-results [aria-selected="true"] .search-palette-label').textContent();
      let release;
      const hold = new Promise(resolve=>{release=resolve});
      await p.route('**/api/search?*', async route=>{
        const q = new URL(route.request().url()).searchParams.get('q');
        if (q.length < 120) await hold;
        await route.fulfill(q==='calendar' ? {status:503,json:{}} : {json:[]});
      });
      await p.goto(base+'/',{waitUntil:'domcontentloaded'});
      await p.waitForFunction(()=>window.__pantheonAppStarted===true,null,{timeout:60000});
      await p.evaluate(()=>document.fonts.ready);
      if (phone) {
        await at('#hamburger-btn').tap();
        await at('#sidebar-search-btn').tap();
        await box.waitFor();
        await key('Escape');
        assert.equal(await focus(),'hamburger-btn');
      }
      await at('#message').fill('Keep the draft');
      await key('Control+k');
      await box.waitFor();
      assert.equal(await focus(),'search-input');
      await box.fill('zzyqfind');
      await status.filter({hasText:'Searching chats'}).waitFor({timeout:4500});
      const motion = () => status.evaluate(e=>getComputedStyle(e,'::before').animationName);
      assert.notEqual(await motion(),'none');
      await p.emulateMedia({reducedMotion:'reduce'});
      assert.equal(await motion(),'none');
      assert.equal(await status.textContent(),'Searching chats…');
      const request = p.waitForRequest(r=>new URL(r.url()).searchParams.get('q')==='calendar');
      await box.fill('calendar');
      await request;
      assert.match(await status.textContent(),/^\d+ results?$/);
      assert.equal(await active(),'Calendar');
      await key('ArrowDown');
      const second = await active();
      assert.notEqual(second,'Calendar');
      await key('Shift+Tab');
      assert.equal(await focus(),'search-input');
      release();
      await status.filter({hasText:'503'}).waitFor();
      assert.equal(await active(),second);
      assert.equal(await motion(),'none');
      await box.fill('z'.repeat(150));
      await status.filter({hasText:'Nothing matches'}).waitFor();
      assert.ok(await status.evaluate(e=>e.clientWidth>0 && e.scrollWidth<=e.clientWidth+1));
      const reply = p.waitForResponse(r=>new URL(r.url()).searchParams.get('q')==='rename');
      await box.fill('rename');
      await key('Enter');
      await status.filter({hasText:'draft'}).waitFor();
      await (await reply).finished();
      await p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
      assert.match(await status.textContent(),/draft/);
      assert.equal(await at('#message').inputValue(),'Keep the draft');
      await key('Escape');
      assert.equal(await focus(),'message');
      assert.equal(await box.getAttribute('aria-activedescendant'),null);
      if (!phone) {
        await p.emulateMedia({reducedMotion:'no-preference'});
        await at('#overflow-plus-btn').focus();
        await key('Enter');
        assert.equal(await focus(),'overflow-attach-btn');
        // Freeze the actual entry to distinguish an immediate keyboard path
        // from one dependent on the reveal ending. Never change app timers.
        await at('#overflow-menu').evaluate(m=>{
          for (const a of m.getAnimations()) if (a.animationName==='ck-reveal') a.pause();
        });
        await at('#overflow-modes-btn').focus();
        await key('ArrowRight');
        const sub = at('.composer-submenu[data-submenu="modes"]');
        await sub.waitFor({timeout:3000});
        assert.ok(await sub.evaluate(m=>m.contains(document.activeElement)));
        await key('Escape');
        assert.equal(await focus(),'overflow-modes-btn');
        await key('Escape');
        assert.equal(await focus(),'overflow-plus-btn');
        await key('Enter');
        // Let the old close fallback expire. It may not hide a new opening.
        await p.waitForTimeout(550);
        assert.equal(await focus(),'overflow-attach-btn');
        assert.ok(await at('#overflow-menu').isVisible());
        assert.equal(await at('#overflow-plus-btn').getAttribute('aria-expanded'),'true');
        await key('Escape');
        await at('#overflow-menu').waitFor({state:'hidden'});
        assert.equal(await focus(),'overflow-plus-btn');
      }
      await c.close();
    }
    assert.deepEqual(errors,[]);
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
"""


def test_palette_feedback_and_return(app_url):  # noqa: F811
    result = subprocess.run(
        [NODE, "-", app_url], cwd=Path(__file__).resolve().parents[1], input=_SCRIPT, text=True,
        capture_output=True, timeout=180,
    )
    assert result.returncode == 0, result.stderr[-4000:]
