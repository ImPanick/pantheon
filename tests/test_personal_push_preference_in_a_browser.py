# SPDX-License-Identifier: AGPL-3.0-or-later
"""One Space, one personal preference change. No device enrollment or delivery."""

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
        viewport:phone ? {width:390,height:844} : {width:1400,height:860},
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

    const admin = await enter(false);
    const read = async p=>(await (await p.request.get(base+'/api/notifications/settings')).json()).push;
    const adminValue = await read(admin);
    const p = await enter(true,member);
    const state = p.locator('#set-notify-push');
    const note = p.locator('#set-notify-push-status, #set-notify-msg').first();
    const control = p.getByRole('switch',{name:'Push to my devices',exact:true});
    const waitForLoad=()=>p.locator('#set-notify-kinds input').first().waitFor();
    const navigate=async()=>{
      const reply=p.waitForResponse(r=>r.url().endsWith('/api/notifications/settings')&&r.request().method()==='GET');
      await p.locator('[data-settings-tab=notifications]').tap();
      await reply;
      await p.waitForFunction(()=>!document.querySelector('#set-notify-msg').textContent);
      await waitForLoad();
    };
    await navigate();
    assert.equal(await read(p),true);
    const writes=[], other=[];
    let hold, release;
    let routeMode='save';
    p.on('request',r=>{
      const path=new URL(r.url()).pathname;
      if (!['GET','HEAD'].includes(r.method()) && /push|notification|mail/.test(path) && path!=='/api/notifications/settings') other.push(path);
    });
    await p.route('**/api/notifications/settings', async r=>{
      if (r.request().method()!=='PUT') {
        if (routeMode==='offline') return r.fulfill({status:503,json:{detail:'Offline.'}});
        return r.continue();
      }
      writes.push(r.request().postDataJSON());
      if (hold) await hold;
      if (routeMode==='refuse' || routeMode==='offline') return r.fulfill({status:503,json:{detail:'Temporarily unavailable.'}});
      if (routeMode==='lost') {
        // A successful commit can lose its reply. Confirm through a read.
        const response=await r.fetch();
        assert.ok(response.ok());
        return r.fulfill({status:502,json:{detail:'No reply.'}});
      }
      return r.continue();
    });
    hold=new Promise(r=>{release=r});
    await state.focus(); await p.keyboard.press('Space');
    await p.waitForFunction(()=>document.querySelector('#set-notify-push-status, #set-notify-msg').textContent.includes('Saving'));
    assert.equal(await state.getAttribute('aria-busy'),'true');
    assert.ok(await state.evaluate(el=>document.activeElement===el));
    assert.equal(await state.isChecked(),false);
    await p.keyboard.press('Space');
    assert.equal(await state.isChecked(),false);
    assert.equal(await read(p),true);
    release();hold=null;
    await p.waitForFunction(()=>document.querySelector('#set-notify-push-status, #set-notify-msg').textContent.includes('Saved'));
    assert.deepEqual(writes,[{push:false}]);
    assert.equal(await read(p),false);
    assert.equal(await state.getAttribute('aria-busy'),null);
    assert.equal(await control.count(),1);
    await p.locator('[data-settings-tab=account]').tap();await navigate();
    assert.equal(await state.isChecked(),false);
    routeMode='refuse';await state.focus();await p.keyboard.press('Space');
    await p.waitForFunction(()=>document.querySelector('#set-notify-push-status, #set-notify-msg').textContent.includes('unavailable'));
    assert.equal(await note.getAttribute('role'),'status');
    assert.equal(await state.isChecked(),await read(p));
    assert.equal(await state.isChecked(),false);
    assert.ok(await state.evaluate(el=>document.activeElement===el));
    assert.equal(await control.count(),1);
    assert.equal(await read(admin),adminValue);
    routeMode='lost';await p.locator('#set-notify-push-row').tap();
    await p.waitForFunction(()=>document.querySelector('#set-notify-push-status, #set-notify-msg').textContent.includes('No reply'));
    assert.equal(await state.isChecked(),true);
    assert.doesNotMatch(await note.innerText(),/Saved/);
    assert.deepEqual(writes,[{push:false},{push:true},{push:true}]);
    await p.reload({timeout:60000});await waitForLoad();
    assert.equal(await control.count(),1);
    assert.equal(await state.isChecked(),true);
    assert.equal(await read(p),true);
    routeMode='offline';await state.focus();await p.keyboard.press('Space');
    await p.waitForFunction(()=>document.querySelector('#set-notify-push-status').textContent.includes('Could not verify'));
    assert.ok(await state.isDisabled());
    assert.doesNotMatch(await note.innerText(),/Saved/);
    routeMode='save';
    await p.locator('[data-settings-tab=account]').tap();await navigate();
    assert.equal(await state.isChecked(),true);
    assert.ok(await state.isEnabled());
    assert.equal(await read(p),true);
    assert.deepEqual(writes,[{push:false},{push:true},{push:true},{push:false}]);
    assert.deepEqual(other,[]);assert.deepEqual(errors,[]);
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1});
"""


def test_personal_push_preference(app_url):  # noqa: F811
    result = subprocess.run(
        [NODE, "-", app_url], input=_SCRIPT, cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, timeout=240,
    )
    assert result.returncode == 0, result.stderr[-4000:]
