# SPDX-License-Identifier: AGPL-3.0-or-later
"""Focus, the phone drawer and a cleared draft keep the real chat controls usable."""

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
    const user = {username:'shellnavigation',password:'Invented-StudioDesk-47'};
    assert.ok((await p.request.post(base+'/api/auth/setup',{data:user})).ok());
    assert.ok((await p.request.post(base+'/api/auth/login',{data:{...user,remember:true}})).ok());
    const ready = () => p.waitForFunction(()=>window.__pantheonAppStarted===true,null,{timeout:60000});
    const load = async (path='/') => {
      await p.goto(base+path, {waitUntil:'domcontentloaded',timeout:60000});
      await ready();
      await p.evaluate(()=>document.fonts.ready);
    };
    const at = s=>p.locator(s);

    const draft = 'Review the gallery lighting before the doors open';
    const message = at('#message');
    await load();
    await at('#ck-ready .ck-pf').first().waitFor();
    assert.equal(await p.getByRole('group',{name:'Chat controls'}).getByRole('button').count(),6);
    for (const [width,height] of [[320,660],[390,844],[820,1024]]) {
      await p.setViewportSize({width,height});
      await message.focus();
      await message.fill(draft);
      await p.waitForFunction(()=>getComputedStyle(document.querySelector('#welcome-screen')).opacity==='1');
      const setup = at('.ck-pf[data-cell="model"]');
      await setup.scrollIntoViewIfNeeded();
      assert.ok(await setup.evaluate(e=>{
        const r=e.getBoundingClientRect();
        return e.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
      }));
      assert.ok(await at('#current-meta').evaluate(e=>e.clientWidth>=e.scrollWidth));
      await p.keyboard.press('Control+k');
      await at('#search-input').fill('skills');
      await p.keyboard.press('Escape');
      await at('#search-overlay').waitFor({state:'hidden'});
      assert.equal(await message.inputValue(),draft);
      await message.fill('');
      const picker = at('#model-picker-btn');
      await picker.waitFor();
      if (width<769) assert.ok((await picker.boundingBox()).height>=44);
      await picker.tap();
      await at('#model-picker-menu').waitFor();
      await message.tap();
      await at('#model-picker-menu').waitFor({state:'hidden'});
      assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    }
    await p.setViewportSize({width:390,height:844});
    await at('#hamburger-btn').tap();
    const fold = at('#boards-section .section-collapse-btn');
    await fold.waitFor();
    assert.equal(await fold.getAttribute('aria-expanded'),'true');
    await fold.press('Space');
    await at('#boards-section.collapsed').waitFor();
    assert.equal(await fold.getAttribute('aria-expanded'),'false');
    await fold.tap();
    assert.equal(await fold.getAttribute('aria-expanded'),'true');
    assert.deepEqual(errors,[]);
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
"""


def test_chat_setup_stays_with_the_composer(app_url):  # noqa: F811
    result = subprocess.run(
        [NODE, "-", app_url], input=_SCRIPT, cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, timeout=240,
    )
    assert result.returncode == 0, result.stderr[-4000:]
