# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Theme chooser and its type, density and finish controls fit the sheet."""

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
    const owner = { username:'framer', password:'Frame' + require('node:crypto').randomUUID() };
    const ctx = await browser.newContext({ viewport:{width:390, height:844}, hasTouch:true,
      isMobile:true, serviceWorkers:'block', reducedMotion:'reduce' });
    await ctx.route('**/*', r => new URL(r.request().url()).origin === base ? r.continue() : r.abort());
    assert.ok((await ctx.request.post(base + '/api/auth/setup', { data:owner })).ok());
    assert.ok((await ctx.request.post(base + '/api/auth/login', { data:owner })).ok());
    const p = await ctx.newPage();
    const errors = [];
    p.on('pageerror', err => errors.push(String(err)));
    await p.goto(base + '/', {waitUntil:'load'});
    await p.waitForFunction(() => window.__pantheonAppStarted === true);
    const at = sel => p.locator(sel);
    await at('#hamburger-btn').tap();
    await at('#tool-theme-btn').tap();
    const tabs = at('#theme-tabs button');
    const panel = at('#theme-tab-customize');
    await tabs.last().tap();
    await panel.waitFor();
    await at('#theme-finish-select').selectOption('glass');
    await at('#theme-frosted-group').waitFor();
    for (const [width,height] of [[320,660],[390,844],[768,1024]]) {
      await p.setViewportSize({width,height});
      await p.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
      const strip = await tabs.evaluateAll(buttons => buttons.map(b => ({
        width:b.clientWidth, text:b.scrollWidth, height:b.clientHeight,
        inside:b.getBoundingClientRect().right <= b.parentNode.getBoundingClientRect().right + 1,
      })));
      assert.equal(strip.length, 2);
      assert.ok(strip.every(b => b.width >= b.text && b.height >= 44 && b.inside), JSON.stringify(strip));
      const layout = await panel.evaluate(el => {
        const r = el.getBoundingClientRect();
        const cells = Array.from(el.querySelectorAll('.theme-fd-row:has(#theme-finish-select) select, #theme-frosted-group .admin-slider'));
        return { overflow:el.scrollWidth - el.clientWidth, cells:cells.map(c => {
          const rect = c.getBoundingClientRect();
          return { id:c.id || 'frosted', inside:rect.left >= r.left - 1 && rect.right <= r.right + 1 && rect.width > 0 };
        }) };
      });
      assert.deepEqual(layout.cells.map(c => c.id), [
        'theme-font-select','theme-density-select','theme-text-size-select','theme-reply-font-select',
        'theme-code-font-select','theme-finish-select','frosted'
      ]);
      assert.equal(layout.overflow, 0, JSON.stringify(layout));
      assert.ok(layout.cells.every(c => c.inside), JSON.stringify(layout));
    }
    // The motion notice belongs only to a paused animated effect. The
    // swatch is still its actual colour after conversion into a text field.
    const notice = at('#theme-reduced-motion-note');
    const effects = at('#theme-bg-pattern-select');
    await effects.selectOption('none');
    assert.equal(await notice.isVisible(), false);
    await effects.selectOption('rain');
    assert.equal(await notice.isVisible(), true);
    await effects.selectOption('none');
    assert.equal(await notice.isVisible(), false);
    const swatch = at('#theme-bg-effect-color');
    await swatch.focus();
    const read = await swatch.evaluate(el => ({
      color:getComputedStyle(el).backgroundColor, value:el.style.backgroundColor,
      text:getComputedStyle(el).color, width:el.clientWidth, height:el.clientHeight
    }));
    assert.ok(read.value && read.value === read.color && read.text === 'rgba(0, 0, 0, 0)', JSON.stringify(read));
    assert.ok(read.width >= 40 && read.height >= 40, JSON.stringify(read));
    const original = await swatch.inputValue();
    // Reproduce the ordering that used to dismiss the parent and leave
    // the picker behind. No frame or timer can run between these keys.
    const immediate = await swatch.evaluate(el => {
      const key = (target, value) => target.dispatchEvent(new KeyboardEvent('keydown', {
        key:value, bubbles:true, cancelable:true
      }));
      key(el, 'Enter');
      const opened = document.activeElement.matches('.cp-popover .cp-hex');
      key(document.activeElement, 'Escape');
      return [opened, !document.querySelector('.cp-popover'), document.activeElement === el];
    });
    assert.deepEqual(immediate, [true, true, true]);
    assert.equal(await panel.isVisible(), true);
    for (const key of ['Enter', 'Space']) {
      await p.keyboard.press(key);
      const hex = at('.cp-popover .cp-hex');
      await hex.waitFor({timeout:3000});
      assert.equal(await hex.evaluate(el => document.activeElement === el), true);
      await p.keyboard.press('Escape');
      await hex.waitFor({state:'hidden',timeout:3000});
      assert.equal(await swatch.evaluate(el => document.activeElement === el), true);
      assert.equal(await swatch.inputValue(), original);
      assert.equal(await panel.isVisible(), true);
    }
    // No sideways swipe should be needed to reach the switch. The existing
    // Escape arbiter leaves a focused field before it closes its window.
    const check = at('#theme-frosted-toggle');
    const start = await check.isChecked();
    await check.focus();
    await p.keyboard.press('Space');
    assert.equal(await check.isChecked(), !start);
    assert.equal(await panel.evaluate(n => n.scrollLeft), 0);
    await p.keyboard.press('Escape');
    assert.ok(await panel.isVisible());
    await p.keyboard.press('Escape');
    await at('#theme-modal').waitFor({state:'hidden'});
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
"""


def test_theme_controls_fit(app_url):  # noqa: F811
    p = subprocess.run(
        [NODE, "-", app_url], input=_SCRIPT, cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, timeout=180,
    )
    assert p.returncode == 0, p.stderr[-4000:]
