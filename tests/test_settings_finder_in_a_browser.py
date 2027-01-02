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
    for (const phone of [false,true]) {
      const p = await enter(phone);
      const search = p.locator('#settings-nav-search');
      const toggle = p.locator('#settings-find-toggle');
      const match = p.locator('[data-settings-search-result]');
      const press = key=>p.keyboard.press(key);
      const focused = sel=>p.waitForFunction(s=>document.activeElement.matches(s),sel);
      if (phone) {
        assert.ok((await toggle.boundingBox()).height>=44);
        await toggle.tap();
      }
      await search.fill('access');
      await press('ArrowDown');
      assert.equal(await search.getAttribute('role'),'combobox');
      assert.equal(await search.getAttribute('aria-expanded'),'true');
      const selected = await search.getAttribute('aria-activedescendant');
      assert.ok(selected);
      assert.equal(await p.locator('#'+selected).getAttribute('aria-selected'),'true');
      assert.equal(await match.first().getAttribute('tabindex'),'-1');
      await press('ArrowUp');
      assert.equal(await search.getAttribute('aria-activedescendant'),await match.last().getAttribute('id'));
      await press('Escape');
      assert.equal(await search.getAttribute('aria-expanded'),'false');
      assert.equal(await search.getAttribute('aria-activedescendant'),null);
      await p.locator('#settings-modal').waitFor();
      if (phone && !await search.isVisible()) await toggle.tap();
      await search.fill('mauve nowhere 55');
      await p.getByText('No settings found',{exact:true}).first().waitFor();
      await search.fill('audit trail');
      assert.equal(await match.first().getAttribute('data-settings-search-result'),'audit');
      if (phone) {
        assert.ok((await match.first().boundingBox()).height>=44);
        await match.first().tap();
      } else {
        await search.dispatchEvent('keydown',{key:'Enter',isComposing:true});
        assert.equal(await search.inputValue(),'audit trail');
        await press('Enter');
      }
      const active = '[data-settings-tab="audit"][aria-current="page"]';
      await focused(active);
      await p.waitForURL('**/settings/audit');
      assert.equal(await search.inputValue(),'');
      await p.reload({timeout:60000});
      await p.waitForFunction(()=>window.__pantheonAppStarted===true,null,{timeout:60000});
      await focused(active);
      const visible = await p.locator(active).evaluate(el=>{
        const a=el.getBoundingClientRect(),b=el.closest('.settings-nav-list').getBoundingClientRect();
        return a.x>=b.x-1 && a.y>=b.y-1 && a.right<=b.right+1 && a.bottom<=b.bottom+1;
      });
      assert.ok(visible);
      await press('z');
      assert.equal(await p.locator('#message').inputValue(),'');
      if (!phone) {
        await search.fill('notifications');
        await press('Tab');
        assert.equal(await search.getAttribute('aria-expanded'),'false');
        assert.equal(await search.inputValue(),'notifications');
        await search.focus();
        await match.first().waitFor();
        await p.locator('#settings-modal .modal-header h4, #settings-modal .modal-header h3, #settings-modal .modal-header h2').first().click();
        assert.equal(await search.getAttribute('aria-expanded'),'false');
      }
      await p.context().close();
    }
    const p = await enter(true,member);
    await p.locator('#settings-find-toggle').tap();
    await p.locator('#settings-nav-search').fill('audit trail');
    assert.equal(await p.locator('[data-settings-search-result=audit]').count(),0);
    await p.locator('#settings-nav-search').fill('notifications');
    await p.locator('[data-settings-search-result=notifications]').tap();
    await p.waitForURL('**/settings/notifications');
    assert.equal(await p.locator('[data-settings-tab=audit]').isVisible(),false);
    await p.context().close();
    assert.deepEqual(errors,[]);
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1});
"""


def test_settings_finder(app_url):  # noqa: F811
    result = subprocess.run(
        [NODE, "-", app_url], input=_SCRIPT, cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, timeout=240,
    )
    assert result.returncode == 0, result.stderr[-4000:]
