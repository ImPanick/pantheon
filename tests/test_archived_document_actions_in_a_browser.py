# SPDX-License-Identifier: AGPL-3.0-or-later
"""One archived document, through the actual Library doors, menu and preview."""

import subprocess
from pathlib import Path

import pytest

from test_the_command_palette_in_a_browser import NODE, _SKIP, app_url  # noqa: F401

pytestmark = pytest.mark.skipif(NODE is None, reason=_SKIP or "")


_SCRIPT = r"""
const assert = require('node:assert/strict');
const {chromium} = require('playwright');
const base = process.argv[2];
const title = 'Studio <inventory> & lighting';
(async () => {
  const browser = await chromium.launch({args:['--no-sandbox']});
  try {
    const errors = [];
    for (const phone of [false, true]) {
      const context = await browser.newContext({
        viewport:phone ? {width:390,height:844} : {width:1366,height:820},
        hasTouch:phone, isMobile:phone, serviceWorkers:'block', reducedMotion:'reduce',
        colorScheme:phone ? 'light' : 'dark',
      });
      await context.route('**/*', r => new URL(r.request().url()).origin === base ? r.continue() : r.abort());
      await context.addInitScript(() => {
        localStorage.setItem('pantheon-ui-visibility', JSON.stringify({'first-run-tours':false}));
        localStorage.setItem('pantheon-hint-drag-to-snap-seen','1');
      });
      const page = await context.newPage();
      const cdp = await context.newCDPSession(page);
      await cdp.send('Emulation.setEmulatedMedia', {features:[
        {name:'prefers-contrast',value:'more'},
        {name:'prefers-reduced-motion',value:'reduce'},
        {name:'prefers-reduced-transparency',value:'reduce'},
        {name:'prefers-color-scheme',value:phone ? 'light' : 'dark'},
      ]});
      page.setDefaultTimeout(30000);
      page.on('pageerror',e => errors.push(e.message));
      const user = {username:'archivist',password:'invented-studio-93'};
      const post = (path,data) => page.request.post(base+path,{data});
      if (!phone) assert.ok((await post('/api/auth/setup',user)).ok());
      assert.ok((await post('/api/auth/login',{...user,remember:true})).ok());
      let id;
      for (const name of ['Rigging notes',title]) {
        const doc = await post('/api/document',{title:name,language:'markdown',content:'Sample notes'});
        assert.ok(doc.ok());
        id = (await doc.json()).id;
        assert.ok((await post('/api/document/'+id+'/archive?archived=true')).ok());
      }
      const url = base+'/api/document/'+id;
      let deletes = 0;
      page.on('request',r => { if (r.method()==='DELETE') deletes++; });
      const find = s => page.locator(s);
      const press = key => page.keyboard.press(key);
      const focus = s => page.waitForFunction(sel => document.activeElement.matches(sel),s);
      await page.goto(base+'/');
      await page.waitForFunction(() => window.__pantheonAppStarted===true);
      if (phone) {
        await find('#hamburger-btn').tap();
        await find('#tool-library-btn').tap();
        await find('[data-doclib-tab=archive]').tap();
      } else {
        await find('#rail-archive').click();
        await find('[data-doclib-tab=archive]').click();
      }
      const row = find('[data-arckey="documents:'+id+'"].memory-item');
      const trigger = row.locator('._arc-doc-menu');
      const menu = find('._lib-dd');
      const cancel = find('#styled-confirm-cancel');
      const confirm = find('#styled-confirm-ok');
      const onTrigger = async () => assert.ok(await trigger.evaluate(b => b===document.activeElement),
        await page.evaluate(() => document.activeElement.outerHTML.slice(0,160)));
      const checkDecision = async () => {
        await cancel.waitFor();
        assert.ok(await find('#doclib-modal').evaluate(m=>m.inert));
        assert.ok((await find('#styled-confirm-overlay [role=dialog]').getAttribute('aria-describedby'))
          .includes('doclib-arc-effect'));
        await focus('#styled-confirm-cancel');
        const surface = await find('#styled-confirm-overlay [role=dialog]').evaluate(el => {
          const box = getComputedStyle(el), overlay = getComputedStyle(el.parentElement);
          const rect = el.getBoundingClientRect();
          return {blur:box.backdropFilter, backdrop:overlay.backdropFilter,
            color:box.backgroundColor,
            inside:rect.left>=0 && rect.top>=0 && rect.right<=innerWidth && rect.bottom<=innerHeight};
        });
        assert.ok(surface.inside);
        assert.equal(surface.blur,'none');
        assert.equal(surface.backdrop,'none');
        assert.doesNotMatch(surface.color,/\/|^rgba\(|^transparent$/);
        assert.ok((await find('#styled-confirm-overlay').innerText()).includes(title));
        assert.equal(await find('#styled-confirm-overlay inventory').count(),0);
      };
      await trigger.waitFor();
      if (phone) {
        await trigger.tap();
        await menu.waitFor();
        for (const btn of [trigger,...await menu.locator('button:visible').all()]) {
          const box = await btn.boundingBox();
          assert.ok(box.height>=44 && box.width>=44);
        }
        await menu.locator('.dropdown-item-danger').tap();
        await checkDecision();
        for (const btn of [cancel,confirm]) assert.ok((await btn.boundingBox()).height>=44);
        await cancel.tap();
        await onTrigger();
        assert.equal(deletes,0);
        await trigger.tap();
        await menu.locator('.dropdown-cancel-mobile').tap();
        await menu.waitFor({state:'hidden'});
        await row.locator('.doclib-card-open').tap();
        await row.locator('.doclib-chat-delete-btn').waitFor();
        for (const button of await row.locator('.doclib-chat-preview-actions button').all()) {
          const box = await button.boundingBox();
          assert.ok(box.width >= 44 && box.height >= 44 && box.x >= 0 && box.x + box.width <= 390);
        }
        await context.close();
        continue;
      }

      await trigger.focus();
      await press('Shift+Tab');
      await press('Tab');
      await onTrigger();
      await press('Enter');
      await menu.waitFor();
      assert.equal(await trigger.getAttribute('aria-expanded'),'true');
      assert.ok((await trigger.getAttribute('aria-label')).includes(title));
      await focus('._lib-dd button:first-child');
      await press('End');
      assert.match(await find(':focus').innerText(),/Select/);
      await press('Home');
      await press('ArrowDown');
      await focus('._lib-dd .dropdown-item-danger');
      await press('Escape');
      await menu.waitFor({state:'hidden'});
      await onTrigger();
      assert.equal(await trigger.getAttribute('aria-expanded'),'false');
      await press('Space');
      await focus('._lib-dd button:first-child');
      await press('Shift+Tab');
      await onTrigger();
      await trigger.click();
      await menu.waitFor();
      await find('#doclib-arc-search').click();
      await menu.waitFor({state:'hidden'});
      await focus('#doclib-arc-search');
      await trigger.focus();
      await press('Shift+Tab');
      await press('Tab');
      await press('Space');
      await focus('._lib-dd button:first-child');
      await press('ArrowDown');
      await press('Enter');
      await checkDecision();
      await press('Shift+Tab');
      await focus('#styled-confirm-ok');
      await press('Tab');
      await press('Enter');  // A reflexive Enter must cancel.
      await onTrigger();
      assert.equal(deletes,0);
      const ask = async () => {
        await trigger.click();
        await menu.locator('.dropdown-item-danger').click();
        await checkDecision();
      };
      await ask();
      await page.mouse.click(8,8);  // Only the confirmation closes.
      await onTrigger();
      await ask();
      await page.goBack();
      await cancel.waitFor({state:'hidden'});
      await onTrigger();
      assert.equal(deletes,0);
      await trigger.click();
      await menu.getByText('Select',{exact:true}).click();
      await focus('#doclib-arc-grid input.memory-select-cb:checked');
      assert.ok((await find(':focus').getAttribute('aria-label')).includes(title));
      assert.match(await find('#doclib-arc-selected-count').innerText(), /^1 selected/i);
      await find('#doclib-arc-bulk-cancel').click();
      await row.locator('.doclib-card-open').click();
      const previewDelete = row.locator('.doclib-chat-delete-btn');
      await previewDelete.click();
      await checkDecision();
      await press('Escape');
      assert.ok(await previewDelete.evaluate(el=>el===document.activeElement));
      await row.locator('.doclib-card-open').click();
      const status = find('#doclib-arc-feedback [role=status]');
      // Hold a refusal while another click tries the same operation.
      let release;
      const held = new Promise(resolve=>{ release=resolve; });
      await page.route(url,async r=>{
        await held;
        await r.fulfill({status:403,json:{detail:'Permission denied'}});
      },{times:1});
      await ask();
      await confirm.click();
      await status.filter({hasText:'Deleting'}).waitFor();
      await trigger.click();
      await menu.locator('.dropdown-item-danger').click();
      assert.equal(await cancel.isVisible(),false);
      release();
      await status.filter({hasText:'403'}).waitFor();
      assert.equal(deletes,1);
      await onTrigger();
      // A 200 without the expected receipt is not a deletion.
      await page.route(url,r=>r.fulfill({json:{id:'another',status:'deleted'}}),{times:1});
      await ask();
      await confirm.click();
      await status.filter({hasText:'Could not confirm'}).waitFor();
      await find('#doclib-arc-feedback button').click();
      await trigger.waitFor();
      assert.equal(deletes,2);
      await ask();
      await confirm.click();
      await row.waitFor({state:'detached'});
      await focus('._arc-doc-menu');
      assert.equal(deletes,3);
      const list = await (await page.request.get(base+'/api/documents/library?archived=true')).json();
      assert.deepEqual(list.documents.map(d=>d.title),['Rigging notes']);
      await find('._arc-doc-menu').click();
      await menu.getByText('Restore',{exact:true}).click();
      await find('._arc-doc-menu').waitFor({state:'detached'});
      await focus('#doclib-arc-search');
      const restored = await (await page.request.get(base+'/api/documents/library')).json();
      assert.ok(restored.documents.some(d=>d.title==='Rigging notes'));
      await context.close();
    }
    assert.deepEqual(errors,[]);
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1});
"""


def test_archived_document_actions(app_url):  # noqa: F811
    result = subprocess.run(
        [NODE, "-", app_url], input=_SCRIPT, cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, timeout=200,
    )
    assert result.returncode == 0, result.stderr[-4000:]
