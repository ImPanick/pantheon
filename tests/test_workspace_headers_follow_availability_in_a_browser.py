# SPDX-License-Identifier: AGPL-3.0-or-later
"""The dock follows connection and permission state without talking to equipment."""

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
    const user = {username:'panestatus',password:'Invented-StudioDesk-47'};
    assert.ok((await p.request.post(base+'/api/auth/setup',{data:user})).ok());
    assert.ok((await p.request.post(base+'/api/auth/login',{data:{...user,remember:true}})).ok());
    const ready = () => p.waitForFunction(()=>window.__pantheonAppStarted===true,null,{timeout:60000});
    const load = async (path='/') => {
      await p.goto(base+path, {waitUntil:'domcontentloaded',timeout:60000});
      await ready();
      await p.evaluate(()=>document.fonts.ready);
    };
    const at = s=>p.locator(s);

    let status=503;
    await p.route('**/api/workstation/**',route=>{
      if (status!==200) return route.fulfill({status,json:{detail:'No studio device connected.'}});
      if (['/api/workstation/screen','/api/workstation/browser'].includes(new URL(route.request().url()).pathname)) {
        return route.fulfill({status:304,body:''});
      }
      return route.fulfill({status:200,json:{holder:'agent',available:false}});
    });
    await load();
    const message = at('#message');
    await message.fill('Unsent garden list');
    await p.keyboard.press('Control+k');
    await at('#search-input').fill('workstation screen');
    await at('#search-results .search-result-item').first().waitFor();
    await p.keyboard.press('Enter');
    await p.waitForFunction(()=>document.activeElement.closest('.ck-pane[data-pane="vm"]'));
    await p.keyboard.press('Escape');
    await p.waitForFunction(()=>document.activeElement.id==='message');
    assert.equal(await message.inputValue(),'Unsent garden list');
    for (const key of ['vm','browser','phone']) await at('.ck-surf[data-surf="'+key+'"]').click();
    const expect = (key,text)=>at('.ck-pane[data-pane="'+key+'"]').locator('.ck-holder').filter({hasText:text}).waitFor();
    await Promise.all(['vm','browser','phone'].map(k=>expect(k,'Unavailable')));
    status=403;
    await expect('vm','No access');
    status=200;
    await Promise.all(['vm','browser'].map(k=>expect(k,'Watching')));
    assert.deepEqual(errors,[]);
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
"""


def test_workspace_headers_follow_availability(app_url):  # noqa: F811
    result = subprocess.run(
        [NODE, "-", app_url], input=_SCRIPT, cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, timeout=240,
    )
    assert result.returncode == 0, result.stderr[-4000:]
