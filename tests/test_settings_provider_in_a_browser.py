# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings through its real launchers, with disposable local accounts."""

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
const owner = {username:'studio', password:'Invented-Studio-43'};
const member = {username:'desk', password:'Invented-Desk-30'};
(async () => {
  const browser = await chromium.launch();
  const errors = [];
  try {
    const enter = async (phone, account=owner) => {
      const ctx = await browser.newContext({
        viewport:phone ? {width:320,height:660} : {width:1400,height:860},
        hasTouch:phone, isMobile:phone, reducedMotion:'reduce',
        colorScheme:phone ? 'light' : 'dark', serviceWorkers:'block',
      });
      await ctx.route('**/*', r=>new URL(r.request().url()).origin===base ? r.continue() : r.abort());
      await ctx.addInitScript(()=>{
        if (window !== window.top) return;
        localStorage.setItem('pantheon-ui-visibility',JSON.stringify({'first-run-tours':false}));
        localStorage.setItem('pantheon-hint-drag-to-snap-seen','1');
      });
      const p = await ctx.newPage();
      p.setDefaultTimeout(12000);
      p.on('pageerror',e=>errors.push(e.message));
      const post = (path,data)=>p.request.post(base+path,{data});
      if (!phone && account===owner) assert.ok((await post('/api/auth/setup',owner)).ok());
      assert.ok((await post('/api/auth/login',{...account, remember:true})).ok());
      if (!phone && account===owner) assert.ok((await post('/api/auth/users',{...member,is_admin:false})).ok());
      await p.goto(base+'/',{timeout:60000});
      await p.waitForFunction(()=>window.__pantheonAppStarted===true,null,{timeout:60000});
      if (phone) {
        await p.locator('#hamburger-btn').tap();
        await p.locator('#user-bar-settings').tap();
      } else await p.locator('#rail-settings').click();
      await p.locator('#settings-modal').waitFor();
      return p;
    };
    for (const phone of [false,true]) {
      const p = await enter(phone);
      const press = key=>p.keyboard.press(key);
      const focus = selector=>p.waitForFunction(s=>document.activeElement.matches(s),selector);
      const calls = [];
      p.on('request',r=>{
        if (r.method()==='POST' && /auth\/settings|model-endpoints|device-auth/.test(r.url())) calls.push(r.method());
      });
      for (const [tab,key] of [['services','adm'],['search','search']]) {
        await p.locator('[data-settings-tab="'+tab+'"]').click();
        const id = '#'+key+'-provider-', opener=p.locator(id+'btn'),menu=p.locator(id+'menu');
        const choice = menu.locator('[role=option]');
        const original = await opener.innerText();
        if (phone) await opener.tap();
        else { await opener.focus(); await press('Enter'); }
        await menu.waitFor();
        const fits = await menu.evaluate(el=>{
          const r = el.getBoundingClientRect();
          return r.top>=0 && r.left>=0 && r.right<=innerWidth && r.bottom<=innerHeight;
        });
        assert.ok(fits, 'the whole picker must fit, including the last visible row');
        await press('Escape');
        await menu.waitFor({state:'hidden'});
        await p.waitForFunction(()=>!document.querySelector('#settings-modal .modal-closing'));
        assert.ok(await p.locator('#settings-modal').isVisible());
        await focus(id+'btn');
        await press('ArrowDown');
        await focus(id+'menu [role=option]');
        assert.equal(await opener.getAttribute('aria-expanded'),'true');
        assert.equal(await menu.getAttribute('role'),'listbox');
        assert.equal(await menu.locator('[aria-selected=true]').count(),1);
        const before=await p.locator(':focus').innerText();
        await press('ArrowDown');
        assert.notEqual(await p.locator(':focus').innerText(),before);
        assert.equal(await opener.innerText(),original);
        await press('End');
        assert.ok(await choice.last().evaluate(e=>document.activeElement===e));
        await press('Home');
        assert.ok(await choice.first().evaluate(e=>document.activeElement===e));
        if (phone) assert.ok((await choice.first().boundingBox()).height>=44);
        await p.goBack();
        await menu.waitFor({state:'hidden'});
        await focus(id+'btn');
        assert.equal(await opener.getAttribute('aria-expanded'),'false');
        assert.equal(await menu.getAttribute('popover'),null);
        assert.equal(await opener.innerText(),original);
        await opener.click();
        await p.locator('#settings-modal .modal-header h4, #settings-modal .modal-header h3, #settings-modal .modal-header h2').first().click();
        await menu.waitFor({state:'hidden'});
        await opener.click();
        await press('Tab');
        await menu.waitFor({state:'hidden'});
        assert.equal(await opener.innerText(),original);
        if (key==='adm') {
          await opener.focus(); await press('Enter');
          await focus(id+'menu [role=option]');
          await press('ArrowDown');
          const picked=await p.locator(':focus').innerText();
          await press('Enter');
          await menu.waitFor({state:'hidden'});
          await focus(id+'btn');
          assert.equal((await opener.innerText()).trim(),picked.trim());
          assert.equal(await p.locator('#adm-epProvider option:checked').innerText(),picked.trim());
        }
      }
      assert.deepEqual(calls,[]);
      await p.context().close();
    }
    assert.deepEqual(errors,[]);
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1});
"""


def test_settings_provider(app_url):  # noqa: F811
    result = subprocess.run(
        [NODE, "-", app_url], input=_SCRIPT, cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, timeout=240,
    )
    assert result.returncode == 0, result.stderr[-4000:]
