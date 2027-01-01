# SPDX-License-Identifier: AGPL-3.0-or-later
"""An editor is shared by several tabs. Each save and preview belongs to just one."""

from pathlib import Path
import subprocess

import pytest

from test_the_command_palette_in_a_browser import NODE, _SKIP, app_url  # noqa: F401

pytestmark = pytest.mark.skipif(NODE is None, reason=_SKIP or "")

_SCRIPT = r"""
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const base = process.argv[2];
(async () => {
  const browser = await chromium.launch();
  try {
    const ctx = await browser.newContext({
      viewport: {width: 1440, height: 900}, reducedMotion: 'reduce', serviceWorkers: 'block'
    });
    await ctx.route('**/*', r => new URL(r.request().url()).origin === base ? r.continue() : r.abort());
    await ctx.addInitScript(() => {
      if (window !== window.top) return;
      localStorage.setItem('pantheon-ui-visibility', JSON.stringify({'first-run-tours': false}));
      localStorage.setItem('pantheon-hint-drag-to-snap-seen', '1');
    });
    const user = {username:'gardener', password:require('node:crypto').randomUUID()+'Ab1'};
    for (const step of ['setup', 'login']) {
      assert.ok((await ctx.request.post(base+'/api/auth/'+step, {data:user})).ok());
    }
    const page = await ctx.newPage();
    const errors = [], histories = [];
    page.on('pageerror', e => errors.push(String(e)));
    page.on('request', req => {
      if (req.url().endsWith('/versions')) histories.push(req.url());
    });
    const at = s => page.locator(s);
    const editor = at('#doc-editor-textarea');
    const root = base+'/api/document';
    const read = async id => (await (await page.request.get(root+'/'+id)).json()).current_content;
    const create = async text => {
      const post = page.waitForResponse(r => r.url() === root && r.request().method() === 'POST');
      await editor.fill(text);
      const {id} = await (await post).json();
      await at('.doc-tab.active .doc-tab-title').filter({hasText:text}).waitFor();
      return id;
    };
    await page.goto(base+'/', {waitUntil:'load'});
    await page.waitForFunction(() => window.__pantheonAppStarted === true);
    await at('#rail-archive').click();
    await at('#doclib-create-btn').click();
    const first = await create('Iris and fern');
    await at('#doc-tab-new-btn').click();
    const second = await create('Garden tools');
    const chip = id => at('.doc-tab[data-doc-id="'+id+'"] .doc-tab-version');
    const panel = at('#doc-version-panel');
    const focused = sel => page.waitForFunction(s => document.activeElement.matches(s), sel);

    // Hold the write on tab two. The request for history must wait for it.
    let release;
    const held = new Promise(r => { release = r; });
    await page.route(root+'/'+second, async r => {
      if (r.request().method() === 'PUT') await held;
      await r.continue();
    }, {times:1});
    const saving = page.waitForRequest(r => r.url() === root+'/'+second && r.method() === 'PUT');
    await editor.fill('Fresh list');
    await chip(first).press('Enter');
    await saving;
    assert.deepEqual(histories, []);
    assert.ok(!await panel.isVisible());
    release();
    await panel.locator('.doc-version-item').first().waitFor();
    assert.deepEqual(histories, [root+'/'+first+'/versions']);
    await focused('#doc-version-close');
    await page.keyboard.press('Escape');
    await focused('.doc-tab.active .doc-tab-version');
    assert.equal(await editor.inputValue(), 'Iris and fern');
    assert.equal(await read(second), 'Fresh list');

    // An explicit restore writes even if the drawer closes first. Its
    // receipt must update this editor before a later close can save it.
    const saved = page.waitForResponse(r => r.url() === root+'/'+first && r.request().method() === 'PUT');
    await editor.fill('Changed list');
    await at('#doc-footer-copy-btn').click();
    await saved;
    await chip(first).press('Space');
    const restore = at('.doc-version-restore[data-version="1"]');
    await restore.waitFor();
    const address = root+'/'+first+'/restore/1';
    let releaseRestore;
    const holding = new Promise(r => { releaseRestore = r; });
    await page.route(address, async r => { await holding; await r.continue(); }, {times:1});
    const restoring = page.waitForRequest(address);
    const restored = page.waitForResponse(address);
    await restore.press('Enter');
    await restoring;
    await page.keyboard.press('Escape');
    await panel.waitFor({state:'hidden'});
    releaseRestore();
    assert.ok((await restored).ok());
    await page.waitForFunction(() => document.querySelector('#doc-editor-textarea').value === 'Iris and fern');
    assert.equal(await read(first), 'Iris and fern');
    assert.deepEqual(histories, [root+'/'+first+'/versions', root+'/'+first+'/versions']);
    histories.length = 0;

    // Keep the drawer open this time. Replacing its list must not
    // leave the keyboard on the page behind it.
    await chip(first).press('Enter');
    await restore.waitFor();
    const versions = root+'/'+first+'/versions';
    let sendHistory;
    const delayed = new Promise(r => { sendHistory = r; });
    await page.route(versions, async r => { await delayed; await r.continue(); }, {times:1});
    const refreshing = page.waitForRequest(versions);
    const refreshed = page.waitForResponse(versions);
    await restore.press('Enter');
    await refreshing;
    await focused('#doc-version-close');
    // Tab must not reach stale preview or restore buttons during the wait.
    assert.equal(await panel.locator('#doc-version-list button').count(), 0);
    sendHistory();
    assert.ok((await refreshed).ok());
    await restore.waitFor();
    await focused('#doc-version-close');
    await page.keyboard.press('Escape');
    await focused('.doc-tab.active .doc-tab-version');
    assert.deepEqual(histories, [root+'/'+first+'/versions', root+'/'+first+'/versions']);
    histories.length = 0;

    // Now refuse a save. Never open the other history over a failed draft.
    await page.route(root+'/'+first, r => r.fulfill({status:503, json:{}}), {times:1});
    await editor.fill('Still editing');
    await chip(second).press('Space');
    await at('#doc-save-retry').waitFor();
    assert.equal(await editor.inputValue(), 'Still editing');
    assert.equal(await read(first), 'Iris and fern');
    assert.ok(!await panel.isVisible());
    assert.deepEqual(histories, []);
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
"""


def test_version_history_follows_only_a_successful_switch(app_url):  # noqa: F811
    result = subprocess.run(
        [NODE, "-", app_url], input=_SCRIPT, cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, timeout=180,
    )
    assert result.returncode == 0, result.stderr[-4000:]
