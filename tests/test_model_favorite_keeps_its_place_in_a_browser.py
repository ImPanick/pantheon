# SPDX-License-Identifier: AGPL-3.0-or-later
"""A favorite is independent of model selection and responds immediately."""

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
    const user = {username:'modeldiscovery',password:'Invented-StudioDesk-47'};
    assert.ok((await p.request.post(base+'/api/auth/setup',{data:user})).ok());
    assert.ok((await p.request.post(base+'/api/auth/login',{data:{...user,remember:true}})).ok());
    const ready = () => p.waitForFunction(()=>window.__pantheonAppStarted===true,null,{timeout:60000});
    const load = async (path='/') => {
      await p.goto(base+path, {waitUntil:'domcontentloaded',timeout:60000});
      await ready();
      await p.evaluate(()=>document.fonts.ready);
    };
    const at = s=>p.locator(s);

    await p.emulateMedia({reducedMotion:'no-preference'});
    await p.route('**/api/models?*',r=>r.fulfill({json:{
      items:[{category:'local',url:base+'/fixture',endpoint_name:'Studio',endpoint_id:'studio',
        models:['gallery','index-card'],models_display:['Gallery','Index card']}],
    }}));
    await load();
    const trigger=at('#model-picker-btn');
    const name=await at('#model-picker-label').innerText();
    await trigger.click();
    const star=at('#model-picker-list .mp-fav-dot').first();
    await star.waitFor();
    await star.hover();
    const ink=()=>star.evaluate(b=>new Promise(resolve=>requestAnimationFrame(()=>resolve(getComputedStyle(b).color))));
    const first=await ink();
    await star.evaluate(b=>Promise.all(b.getAnimations().map(a=>a.finished)));
    assert.equal(await ink(),first);
    const label=await star.getAttribute('aria-label');
    const mark=await star.textContent();
    assert.equal(await star.getAttribute('aria-pressed'),'false');
    await star.press('Space');
    await at('#model-picker-list .mp-fav-dot[aria-pressed=true]:focus').waitFor();
    assert.equal(await star.getAttribute('aria-label'),label);
    assert.notEqual(await star.textContent(),mark);
    assert.equal(await at('#model-picker-label').innerText(),name);
    await p.keyboard.press('Escape');
    await at('#model-picker-menu').waitFor({state:'hidden'});
    assert.ok(await trigger.evaluate(e=>document.activeElement===e));
    assert.deepEqual(errors,[]);
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
"""


def test_model_favorite_keeps_its_place(app_url):  # noqa: F811
    result = subprocess.run(
        [NODE, "-", app_url], input=_SCRIPT, cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, timeout=240,
    )
    assert result.returncode == 0, result.stderr[-4000:]
