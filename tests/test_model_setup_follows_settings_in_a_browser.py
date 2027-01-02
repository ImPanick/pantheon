# SPDX-License-Identifier: AGPL-3.0-or-later
"""One Add Models permission for the chat setup action and model menu."""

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

    const auth = context.request;
    for (const name of ['member','operator']) {
      const profile={username:name,password:'Invented-Gallery-89'};
      assert.ok((await auth.post(base+'/api/auth/users',{data:profile})).ok());
    }
    assert.ok((await auth.put(base+'/api/auth/roles/operator',{data:{overrides:{can_run_instance:true}}})).ok());
    assert.ok((await auth.put(base+'/api/auth/users/operator/role',{data:{role:'operator'}})).ok());
    for (const [name,canAdd] of [['member',false],['operator',true]]) {
      await context.clearCookies();
      assert.ok((await auth.post(base+'/api/auth/login',{data:{username:name,password:'Invented-Gallery-89',remember:true}})).ok());
      await load();
      const picker = at('#model-picker-btn');
      const menu = at('#model-picker-menu');
      const add = at('#model-picker-add-models-btn');
      await at('.ck-pf[data-cell=model]').waitFor();
      await picker.press('Enter');
      await menu.locator('.model-switch-empty,.model-picker-empty-add').first().waitFor();
      assert.equal(await add.isVisible(),canAdd);
      assert.equal(await menu.locator('.model-picker-empty-add').isVisible(),canAdd);
      assert.equal(await picker.getAttribute('aria-expanded'),'true');
      await p.keyboard.press('Escape');
      await menu.waitFor({state:'hidden'});
      assert.ok(await picker.evaluate(b=>b===document.activeElement));
      assert.equal(await picker.getAttribute('aria-expanded'),'false');
      // The desktop pill also opens from the extra space above and below
      // its label. Escape should return to the button from either edge.
      const box = await picker.boundingBox();
      const y = canAdd ? box.y - 3 : box.y + box.height + 3;
      await p.mouse.click(box.x + box.width / 2, y);
      await menu.waitFor();
      assert.equal(await add.isVisible(),canAdd);
      await p.keyboard.press('Escape');
      await menu.waitFor({state:'hidden'});
      assert.ok(await picker.evaluate(b=>b===document.activeElement));
      await at('.ck-pf[data-cell=model]').click();
      if (canAdd) {
        await p.waitForURL('**/settings/services');
      } else {
        await menu.waitFor();
        await add.evaluate(b=>b.click());
        assert.ok(await menu.isVisible());
        await p.keyboard.press('Escape');
        await menu.waitFor({state:'hidden'});
        assert.ok(await at('.ck-pf[data-cell=model]:focus').count());
        assert.equal(new URL(p.url()).pathname,'/');
        assert.equal(await at('#settings-modal').isVisible(),false);
      }
    }
    assert.deepEqual(errors,[]);
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
"""


def test_model_setup_follows_settings(app_url):  # noqa: F811
    result = subprocess.run(
        [NODE, "-", app_url], input=_SCRIPT, cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, timeout=240,
    )
    assert result.returncode == 0, result.stderr[-4000:]
