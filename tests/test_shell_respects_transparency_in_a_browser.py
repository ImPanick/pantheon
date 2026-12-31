# SPDX-License-Identifier: AGPL-3.0-or-later
"""Follow reduced transparency without overwriting the chosen finish."""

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
    const user = {username:'shellmaterial',password:'Invented-StudioDesk-47'};
    assert.ok((await p.request.post(base+'/api/auth/setup',{data:user})).ok());
    assert.ok((await p.request.post(base+'/api/auth/login',{data:{...user,remember:true}})).ok());
    const ready = () => p.waitForFunction(()=>window.__pantheonAppStarted===true,null,{timeout:60000});
    const load = async (path='/') => {
      await p.goto(base+path, {waitUntil:'domcontentloaded',timeout:60000});
      await ready();
      await p.evaluate(()=>document.fonts.ready);
    };
    const at = s=>p.locator(s);

    const dev = await context.newCDPSession(p);
    const reduce = value=>dev.send('Emulation.setEmulatedMedia',{features:[
      {name:'prefers-reduced-transparency',value},
      {name:'prefers-reduced-motion',value:'reduce'},
    ]});
    const opaque = async selector=>{
      const el=at(selector);
      await el.waitFor();
      const state=await el.evaluate(e=>{
        const style=getComputedStyle(e);
        const ctx=document.createElement('canvas').getContext('2d');
        ctx.fillStyle=style.backgroundColor;
        ctx.fillRect(0,0,1,1);
        return [style.backdropFilter,ctx.getImageData(0,0,1,1).data[3]];
      });
      assert.deepEqual(state,['none',255],selector);
    };
    await load();
    await at('#rail-theme').click();
    await at('#theme-tabs [data-tab=theme-tab-customize]').click();
    await at('#theme-finish-select').selectOption('glass');
    const frost=at('#theme-frosted-toggle');
    if (!await frost.isChecked()) await frost.press('Space');
    await at('#close-theme-popup').click();
    await at('#theme-modal').waitFor({state:'hidden'});
    const glass = ()=>at('#sidebar').evaluate(e=>getComputedStyle(e).backdropFilter);
    assert.match(await glass(),/blur/);
    await reduce('reduce');
    for (const s of ['#sidebar','#icon-rail','#chat-container','.chat-input-box','#ck-workspace']) await opaque(s);
    await at('#model-picker-btn').click();
    await opaque('#model-picker-menu');
    await at('#message').click();
    await p.keyboard.press('Control+k');
    await opaque('#search-overlay .search-popup');
    assert.equal(await at('#search-overlay').evaluate(e=>getComputedStyle(e).backdropFilter),'none');
    await p.keyboard.press('Escape');
    await reduce('no-preference');
    assert.match(await glass(),/blur/);
    assert.equal(await at('html').getAttribute('data-ck-finish'),'glass');
    assert.deepEqual(errors,[]);
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
"""


def test_shell_respects_transparency(app_url):  # noqa: F811
    result = subprocess.run(
        [NODE, "-", app_url], input=_SCRIPT, cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, timeout=240,
    )
    assert result.returncode == 0, result.stderr[-4000:]
