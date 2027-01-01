# SPDX-License-Identifier: AGPL-3.0-or-later
"""Keyboard and pointer behavior behind the three B1576 census sites."""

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
    const errors = [], writes = [];
    const owner = { username: 'paper', password: 'Invented-Paper-47' };
    const ctx = await browser.newContext({
      viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce', serviceWorkers: 'block'
    });
    await ctx.route('**/*', r => new URL(r.request().url()).origin === base ? r.continue() : r.abort());
    await ctx.addInitScript(() => {
      if (window !== window.top) return;
      localStorage.setItem('pantheon-ui-visibility', JSON.stringify({ 'first-run-tours': false }));
      localStorage.setItem('pantheon-hint-drag-to-snap-seen', '1');
    });
    assert.ok((await ctx.request.post(base + '/api/auth/setup', { data: owner })).ok());
    assert.ok((await ctx.request.post(base + '/api/auth/login', { data: { ...owner, remember: true } })).ok());
    const p = await ctx.newPage();
    p.on('pageerror', e => errors.push(String(e)));
    p.on('request', req => {
      if (req.method() !== 'GET' && /^\/api\/(notes|labels)(\/|$)/.test(new URL(req.url()).pathname)) {
        writes.push(req.method());
      }
    });
    const at = s => p.locator(s);
    const press = key => p.keyboard.press(key);
    const focused = s => p.waitForFunction(sel => document.activeElement.matches(sel), s, { timeout: 4500 });
    const home = async () => {
      await p.goto(base + '/', { waitUntil: 'load' });
      await p.waitForFunction(() => window.__pantheonAppStarted === true);
      await at('#message').waitFor();
    };
    await p.route('**/api/notes/shared', r => r.fulfill({ json: { notes: [{
      id:'shared-studio', title:'Studio inventory', content:'Blue paper',
      shared: { share:'studio', owner:'sable', role:'editor' },
    }] } }));
    await home();
    const start = at('#sidebar-new-labeled-chat-btn');
    await start.focus();
    await press('Enter');
    await focused('.chat-label-sheet input');
    await press('Shift+Tab');
    await focused('.chat-label-sheet button');
    assert.equal(await at(':focus').innerText(), 'Cancel');
    await press('Tab');
    await focused('.chat-label-sheet input');
    await press('Escape');
    await focused('#sidebar-new-labeled-chat-btn');
    await start.click();
    await focused('.chat-label-sheet input');
    await p.mouse.click(8, 24);
    await focused('#sidebar-new-labeled-chat-btn');
    assert.equal(await at('.chat-label-sheet').count(), 0);

    // Loading, unavailable and empty labels must all keep the same
    // keyboard boundary, even before there is a checkbox to focus.
    for (const reply of [{ status: 503, json: {} }, { json: { labels: [] } }]) {
      let release;
      const held = new Promise(resolve => { release = resolve; });
      await p.route('**/api/labels', async r => {
        await held;
        await r.fulfill(reply);
      }, { times: 1 });
      await start.focus();
      await press('Enter');
      await focused('.chat-label-sheet button');
      await press('Tab');
      await focused('.chat-label-sheet button');
      assert.equal(await at(':focus').innerText(), 'Cancel');
      release();
      await at('.chat-label-picks').filter({ hasText: reply.status ? 'Could not load' : 'No labels' }).waitFor();
      await press('Shift+Tab');
      await focused('.chat-label-sheet button');
      assert.equal(await at(':focus').innerText(), 'Cancel');
      await press('Escape');
      await focused('#sidebar-new-labeled-chat-btn');
    }

    await at('#rail-notes').click();
    const card = at('.notes-shared-card');
    await card.focus();
    await press('Enter');
    const title = at('.note-shared-title');
    await focused('.note-shared-title');
    await title.fill('A draft to keep');
    await press('Shift+Tab');
    await focused('.note-shared-save');
    await press('Tab');
    await focused('.note-shared-title');
    // Escape from a button used to hide the draft with no question. A
    // backdrop press could also close it behind its own confirmation.
    await at('.note-shared-close').focus();
    await press('Escape');
    await focused('#styled-confirm-cancel');
    await press('Escape');
    await focused('.note-shared-close');
    assert.equal(await title.inputValue(), 'A draft to keep');
    await p.mouse.click(6, 15);
    await focused('#styled-confirm-cancel');
    await press('Enter');
    await p.waitForTimeout(360); // past the backdrop animation's 300 ms fallback
    assert.ok(await title.isVisible());
    assert.equal(await title.inputValue(), 'A draft to keep');
    await at('.note-shared-close').click();
    await focused('#styled-confirm-cancel');
    await press('Tab');
    await focused('#styled-confirm-ok');
    await press('Enter');
    await focused('.notes-shared-card');
    assert.equal(await at('.note-shared-modal').count(), 0);
    assert.ok(await at('#notes-pane').isVisible());
    assert.deepEqual(writes, []);

    // The census excludes the non-modal container only. Every delegated
    // action must still be a named native button operated from the keyboard.
    // Open Apollo normally and supply two inert stops without calling a model.
    await home();
    await p.route('**/api/apollo/attention**', r => r.fulfill({ json: {
      stops:[{ what:'Paper order', anchor:null }, { what:'Frame samples', anchor:null }]
    } }));
    await at('#rail-assistant').click();
    await at('#apollo-orb').waitFor();
    assert.ok(await p.evaluate(() => window.pantheonOrb.attention()));
    const bubble = at('.apollo-orb-bubble');
    assert.equal(await bubble.getAttribute('role'), 'dialog');
    assert.equal(await bubble.getAttribute('aria-modal'), 'false');
    const controls = () => bubble.locator('[data-act]').evaluateAll(nodes => nodes.map(n => [
      n.tagName, n.type, n.getAttribute('aria-label'), n.disabled, n.tabIndex
    ]));
    assert.deepEqual(await controls(), [
      ['BUTTON', 'button', 'End the tour', false, 0],
      ['BUTTON', 'button', 'Previous', true, 0],
      ['BUTTON', 'button', 'Next', false, 0]
    ]);
    await bubble.getByRole('button', {name:'End the tour'}).focus();
    await press('Tab');
    await focused('.apollo-orb-bubble [data-act=next]');
    await press('Enter');
    await bubble.getByRole('button', {name:'Done', exact:true}).waitFor();
    assert.match(await bubble.innerText(), /Frame samples/);
    await press('Shift+Tab');
    await focused('.apollo-orb-bubble [data-act=back]');
    await press('Space');
    assert.match(await bubble.innerText(), /Paper order/);
    await bubble.getByRole('button', {name:'End the tour'}).press('Enter');
    assert.equal(await bubble.count(), 0);
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
"""


def test_transient_dialog_keys(app_url):  # noqa: F811
    result = subprocess.run(
        [NODE, "-", app_url], input=_SCRIPT, cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, timeout=210,
    )
    assert result.returncode == 0, result.stderr[-4000:]
