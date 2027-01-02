# SPDX-License-Identifier: AGPL-3.0-or-later
"""Audit shows a pending read, recovers by keyboard and ignores a late failure."""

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
    const user = {username:'auditrecovery',password:'Invented-StudioDesk-47'};
    assert.ok((await p.request.post(base+'/api/auth/setup',{data:user})).ok());
    assert.ok((await p.request.post(base+'/api/auth/login',{data:{...user,remember:true}})).ok());
    const ready = () => p.waitForFunction(()=>window.__pantheonAppStarted===true,null,{timeout:60000});
    const load = async (path='/') => {
      await p.goto(base+path, {waitUntil:'domcontentloaded',timeout:60000});
      await ready();
      await p.evaluate(()=>document.fonts.ready);
    };
    const at = s=>p.locator(s);

    let release, late, reads=0;
    const stalled = new Promise(resolve=>{release=resolve});
    const delayed = new Promise(resolve=>{late=resolve});
    await p.route('**/api/admin/audit/trail?*',async route=>{
      const url=new URL(route.request().url());
      if (++reads===1) await stalled;
      else if (url.searchParams.get('party')==='Stalled') await delayed;
      else return route.continue();
      return route.fulfill({status:503,json:{detail:'Offline for this test.'}});
    });
    await load();
    await at('#rail-settings').click();
    await at('[data-settings-tab=audit]').click();
    await at('#audit-summary[role=status]').waitFor();
    assert.equal(await at('#audit-body').getAttribute('aria-busy'),'true');
    assert.match(await at('#audit-summary').innerText(),/Loading/);
    release();
    await at('#audit-body').getByRole('button',{name:'Try again',exact:true}).press('Enter');
    await at('#audit-body tbody tr').first().waitFor();
    assert.ok(await at('#audit-refresh:focus').count());
    const field=at('#audit-party');
    const sent=p.waitForRequest(r=>r.url().includes('party=Stalled'));
    await field.fill('Stalled');
    await sent;
    await field.fill(user.username);
    await at('#audit-body tbody tr').first().waitFor();
    const old=p.waitForResponse(r=>r.url().includes('party=Stalled'));
    late();
    await (await old).finished();
    await p.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
    assert.ok(await at('#audit-body tbody tr').count());
    assert.ok(await at('#audit-party:focus').count());
    assert.equal(await at('#audit-body').getAttribute('aria-busy'),'false');
    assert.equal(await at('#audit-csv').evaluate(a=>new URL(a.href).searchParams.get('party')),user.username);
    await field.fill('NoSuchStudio692');
    await at('#audit-body').getByRole('button',{name:'Show everything'}).press('Enter');
    await at('#audit-body tbody tr').first().waitFor();
    assert.equal(await field.inputValue(),'');
    assert.ok(await at('#audit-refresh:focus').count());

    const first=at('#audit-body tbody tr').first();
    const raw=await first.locator('td').allTextContents();
    const headers=await at('#audit-body th[scope=col]').allTextContents();
    assert.equal(raw.length,6);
    assert.equal(headers.length,raw.length);
    await p.setViewportSize({width:320,height:660});
    await first.scrollIntoViewIfNeeded();
    const captions=first.locator('.audit-field[aria-hidden="true"]');
    await captions.first().waitFor({state:'visible'});
    assert.equal(await at('#audit-body').getByRole('columnheader').count(),headers.length);
    assert.equal(await first.getByRole('cell').count(),raw.length);
    assert.deepEqual(await captions.evaluateAll(nodes=>nodes.map(n=>
      JSON.parse(getComputedStyle(n,'::before').content))),headers);
    assert.deepEqual(await first.locator('td').allTextContents(),raw);
    assert.ok(await at('#audit-body').evaluate(b=>b.scrollWidth<=b.clientWidth+1));
    assert.deepEqual(errors,[]);
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
"""


def test_audit_retries_respect_the_latest_filter(app_url):  # noqa: F811
    result = subprocess.run(
        [NODE, "-", app_url], input=_SCRIPT, cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, timeout=240,
    )
    assert result.returncode == 0, result.stderr[-4000:]
