# SPDX-License-Identifier: AGPL-3.0-or-later
"""A direct Skills URL keeps keystrokes out of the draft behind the window."""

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
      viewport:{width:1440,height:900}, hasTouch:false, isMobile:false,
      serviceWorkers:'block', reducedMotion:'reduce', colorScheme:'light',
    });
    await context.route('**/*', r=>new URL(r.request().url()).origin===base ? r.continue() : r.abort());
    await context.addInitScript(()=>{
      if (window===window.top) localStorage.setItem('pantheon-ui-visibility', JSON.stringify({'first-run-tours':false}));
    });
    const p = await context.newPage();
    const errors = [];
    p.on('pageerror',e=>errors.push(e.message));
    const user = {username:'skillsreturn',password:'Invented-StudioDesk-47'};
    assert.ok((await p.request.post(base+'/api/auth/setup',{data:user})).ok());
    assert.ok((await p.request.post(base+'/api/auth/login',{data:{...user,remember:true}})).ok());
    const ready = () => p.waitForFunction(()=>window.__pantheonAppStarted===true,null,{timeout:60000});
    const load = async (path='/') => {
      await p.goto(base+path, {waitUntil:'domcontentloaded',timeout:60000});
      await ready();
      await p.evaluate(()=>document.fonts.ready);
    };
    const at = s=>p.locator(s);

    await load('/skills');
    await at('#skills-modal:not(.hidden)').waitFor();
    const inside = ()=>document.getElementById('skills-modal').contains(document.activeElement);
    await p.waitForFunction(inside);
    await p.keyboard.press('z');
    assert.equal(await at('#message').inputValue(),'');
    await p.keyboard.press('Tab');
    assert.ok(await p.evaluate(inside));
    await p.keyboard.press('Escape');
    await at('#skills-modal').waitFor({state:'hidden'});
    await p.waitForURL(base+'/');
    await at('#message:focus').waitFor();
    await p.keyboard.press('Control+k');
    await at('#search-input').fill('skills');
    await at('#search-results').getByText('Skills',{exact:true}).first().waitFor();
    await p.keyboard.press('Enter');
    await at('#skills-modal:not(.hidden)').waitFor();
    await p.waitForFunction(inside);
    // A phone has no visible move handle. Verify that its fallback
    // still keeps an attached keyboard inside the restored window.
    const phone = await browser.newContext({
      viewport:{width:320,height:660}, hasTouch:true, isMobile:true,
      storageState:await context.storageState(), serviceWorkers:'block',
      reducedMotion:'reduce', colorScheme:'light',
    });
    await phone.route('**/*', r=>new URL(r.request().url()).origin===base ? r.continue() : r.abort());
    const small = await phone.newPage();
    small.on('pageerror',e=>errors.push(e.message));
    await small.goto(base+'/skills',{waitUntil:'domcontentloaded',timeout:60000});
    await small.locator('#skills-modal:not(.hidden)').waitFor();
    await small.waitForFunction(inside);
    await small.evaluate(()=>document.fonts.ready);
    await small.keyboard.press('z');
    assert.equal(await small.locator('#message').inputValue(),'');
    await small.keyboard.press('Tab');
    assert.ok(await small.evaluate(inside));
    // A wrapped toolbar must never put results on top of the query.
    const search = small.locator('#skills-search');
    await small.locator('#skills-list .skill-card-header').first().waitFor();
    await search.tap();
    assert.ok(await search.evaluate(e=>e===document.activeElement));
    await search.fill('no-such-sample-skill');
    assert.equal(await search.inputValue(),'no-such-sample-skill');
    await search.clear();
    const tabs = small.locator('#skills-modal .skills-view-tabs [role=tab]');
    assert.equal(await tabs.count(),4);
    assert.ok(await tabs.evaluateAll(nodes=>nodes.every(b=>{
      const r=b.getBoundingClientRect(), text=document.createRange();
      text.selectNodeContents(b.lastChild);
      const t=text.getBoundingClientRect();
      return r.width>=44 && r.height>=44 && t.width>0 &&
        t.left>=r.left-.5 && t.right<=r.right+.5 &&
        [t.left+1,t.right-1].every(x=>b.contains(document.elementFromPoint(x,r.y+r.height/2)));
    })));
    const first = small.locator('#skills-list .skill-card-toggle').first();
    const name = await first.innerText();
    await first.tap();
    const back = small.locator('#skills-list .doclib-card-expanded .skill-back-to-list');
    await back.tap();
    await back.waitFor({state:'hidden'});
    assert.equal(await first.innerText(),name);
    assert.equal(await first.getAttribute('aria-expanded'),'false');
    assert.ok(await first.evaluate(e=>document.activeElement===e));
    await small.keyboard.press('Escape');
    await small.waitForURL(base+'/');
    await small.locator('#message:focus').waitFor();
    await phone.close();
    assert.deepEqual(errors,[]);
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
"""


def test_skills_route_owns_typing(app_url):  # noqa: F811
    result = subprocess.run(
        [NODE, "-", app_url], input=_SCRIPT, cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, timeout=240,
    )
    assert result.returncode == 0, result.stderr[-4000:]
