# SPDX-License-Identifier: AGPL-3.0-or-later
"""Library labels and restored focus through the phone drawer and browser reload."""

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
  try {
    const context = await browser.newContext({
      viewport:{width:320,height:660}, hasTouch:true, isMobile:true,
      serviceWorkers:'block', reducedMotion:'reduce', colorScheme:'light',
    });
    await context.route('**/*', r=>new URL(r.request().url()).origin===base ? r.continue() : r.abort());
    await context.addInitScript(()=>{
      if (window===window.top) localStorage.setItem('pantheon-ui-visibility', JSON.stringify({'first-run-tours':false}));
    });
    const p = await context.newPage();
    const errors = [];
    p.on('pageerror',e=>errors.push(e.message));
    const user = {username:'studiodesk',password:'Invented-StudioDesk-47'};
    assert.ok((await p.request.post(base+'/api/auth/setup',{data:user})).ok());
    assert.ok((await p.request.post(base+'/api/auth/login',{data:{...user,remember:true}})).ok());
    const ready = () => p.waitForFunction(()=>window.__pantheonAppStarted===true,null,{timeout:60000});
    const show = async name => {
      await p.waitForURL('**/library/'+name);
      await p.locator('#doclib-lib-tabs [data-doclib-tab="'+name+'"].active').waitFor();
      await p.evaluate(()=>document.fonts.ready);
      await p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
    };
    const fit = async () => {
      const info = await p.locator('#doclib-lib-tabs .lib-tab').evaluateAll(nodes=>nodes.map(b=>{
        const r=b.getBoundingClientRect(), t=document.createRange();
        t.selectNodeContents(b.lastChild);
        const text=t.getBoundingClientRect();
        return {label:b.textContent.trim(),width:r.width,height:r.height,
          fits:text.width>0 && text.left>=r.left-.5 && text.right<=r.right+.5,
          hit:[.1,.5,.9].every(f=>b.contains(document.elementFromPoint(r.x+r.width*f,r.y+r.height/2)))};
      }));
      assert.equal(info.length,4);
      for (const row of info) {
        assert.ok(row.fits && row.hit && row.height>=44 && row.width>=44,JSON.stringify(row));
      }
    };
    await p.goto(base+'/',{timeout:60000});
    await ready();
    await p.locator('#hamburger-btn').tap();
    await p.locator('#tool-library-btn').tap();
    await p.locator('[data-doclib-tab=archive]').tap();
    await show('archive');
    await fit();
    // One Back must leave the page. One Forward must revisit it,
    // without stopping on the hidden drawer that launched it.
    await p.goBack();
    await p.waitForURL(base+'/');
    await p.locator('#doclib-modal').waitFor({state:'detached'});
    await p.locator('#hamburger-btn:focus').waitFor();
    await p.goForward();
    await show('archive');
    await p.locator('#doclib-lib-tabs [data-doclib-tab=archive]:focus').waitFor();
    await p.reload({timeout:60000});
    await ready();await show('archive');
    const current=p.locator('#doclib-lib-tabs [aria-current=page]');
    assert.equal(await current.count(),1);
    assert.ok(await current.evaluate(b=>document.activeElement===b));
    const draft=p.locator('#message'), before=await draft.inputValue();
    await p.keyboard.press('z');
    assert.equal(await draft.inputValue(),before);
    await p.keyboard.press('Shift+Tab');
    await p.keyboard.press('Enter');
    await show('research');
    assert.equal(await current.getAttribute('data-doclib-tab'),'research');
    await p.keyboard.press('Tab');
    await p.keyboard.press('Space');
    await show('archive');
    await p.setViewportSize({width:390,height:844});
    await fit();
    assert.deepEqual(errors,[]);
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
"""


def test_library_section_return(app_url):  # noqa: F811
    result = subprocess.run(
        [NODE, "-", app_url], input=_SCRIPT, cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, timeout=240,
    )
    assert result.returncode == 0, result.stderr[-4000:]
