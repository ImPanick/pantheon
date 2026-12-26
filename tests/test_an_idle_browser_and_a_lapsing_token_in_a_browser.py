# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2740`, `B2741` in a real browser: stepping away, and a token's last day.

The real app out of process. An admin picks how long a browser may sit
untouched, with the password the card asks for. Then nobody touches the page:
the browser's own clock is moved on, a minute before the limit the notice
shows, its button keeps the person in, and left alone the page ends on the
sign-in page with the session gone from the server. Then a token is made in
Integrations, which says which day it stops.

Skipped, with the reason, where node, `playwright` or its Chromium is missing.
"""
from __future__ import annotations

import json
import os
import subprocess

import pytest

from test_the_command_palette_in_a_browser import NODE, ROOT, _SKIP, app_url  # noqa: F401

if NODE is None and os.environ.get("PANTHEON_REQUIRE_BROWSER") == "1":
    raise RuntimeError(f"PANTHEON_REQUIRE_BROWSER is set and {_SKIP}")
pytestmark = pytest.mark.skipif(NODE is None, reason=_SKIP or "")

_SCRIPT = r"""
const { chromium } = require('playwright');
const [BASE, SHOTS] = process.argv.slice(2);
const MINUTE = 60 * 1000;
(async () => {
  const browser = await chromium.launch({ args: ['--no-sandbox'] });
  const out = { errors: [] };
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 }, serviceWorkers: 'block' });
  await ctx.addInitScript(() => {
    try { localStorage.setItem('pantheon-ui-visibility', JSON.stringify({ 'first-run-tours': false })); } catch (_) {}
  });
  const page = await ctx.newPage();
  page.on('pageerror', (e) => out.errors.push((e && e.message) || String(e)));
  const shot = async (name) => { if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.png` }); };
  const creds = { username: 'ada', password: 'ada-pass-1234' };
  await page.request.post(BASE + '/api/auth/setup', { data: creds });
  await page.request.post(BASE + '/api/auth/login', { data: { ...creds, remember: true } });
  const start = async (tab) => {
    await page.goto(BASE + '/', { waitUntil: 'load' });
    await page.waitForFunction(() => window.__pantheonAppStarted === true && window._isAdmin === true, null, { timeout: 90000 });
    if (!tab) return;
    await page.evaluate(() => document.getElementById('rail-settings').click());
    await page.waitForSelector('#settings-modal:not(.hidden)', { timeout: 15000 });
    await page.click(`#settings-modal [data-settings-tab="${tab}"]`);
  };

  // A token, and the day it stops.
  await start();
  await page.evaluate(() => document.getElementById('rail-workbench').click());
  await page.click('.workbench-room-tab[data-room="integrations"]');
  await page.click('#unified-intg-add-btn');
  await page.click('.uf-add-menu .uf-type-option[data-value="token"]');
  await page.waitForSelector('#uf-token-days');
  out.lasts = await page.evaluate(() => { const s = document.getElementById('uf-token-days'); return s.options[s.selectedIndex].textContent; });
  await page.fill('#uf-token-name', 'nightly script');
  await page.click('#uf-token-create');
  await page.waitForSelector('#uf-token-value:not(:empty)');
  out.made = await page.textContent('#uf-token-msg');
  await page.click('#uf-token-cancel');   // the picture never holds a token
  await page.waitForFunction(() => document.getElementById('unified-integrations-list').textContent.includes('Works until'));
  await shot('token-end-date');

  // The admin's limit, with the password it asks for.
  await start('users');
  await page.waitForFunction(() => document.getElementById('adm-sessionIdle').value === '1440');
  const said = () => page.textContent('#adm-require2faMsg');
  await page.selectOption('#adm-sessionIdle', '15');
  await page.waitForFunction(() => document.getElementById('adm-require2faMsg').textContent.includes('password'));
  out.noPassword = await page.inputValue('#adm-sessionIdle');
  await page.fill('#adm-require2faPassword', creds.password);
  await page.selectOption('#adm-sessionIdle', '15');
  await page.waitForFunction(() => document.getElementById('adm-require2faMsg').textContent.startsWith('Saved'));
  out.saved = await said();
  await page.locator('#adm-sessionIdleLabel').scrollIntoViewIfNeeded();
  await shot('step-away-setting');

  // Nobody touches the page: its clock is moved on.
  await page.clock.install();
  await start();
  await page.waitForTimeout(1500);
  const notice = () => page.evaluate(() => { const t = document.getElementById('toast'); return t && t.classList.contains('show') ? t.textContent : ''; });
  await page.clock.fastForward(13 * MINUTE);
  await page.waitForTimeout(500);
  out.early = (await notice()).includes('signed out');
  await page.clock.fastForward(1.2 * MINUTE);
  await page.waitForFunction(() => document.getElementById('toast').textContent.includes('signed out'), null, { timeout: 10000 });
  out.notice = await notice();
  await page.waitForTimeout(700);   // the notice slides in
  await shot('step-away-notice');
  await page.click('#toast button:has-text("Stay signed in")');
  await page.waitForTimeout(300);
  out.after = (await notice()).includes('signed out');
  await page.clock.fastForward(5 * MINUTE);   // past the first limit
  await page.waitForTimeout(500);
  out.stayed = !page.url().includes('/login');
  await page.clock.fastForward(16 * MINUTE);
  await page.waitForURL('**/login**', { timeout: 20000 });
  await page.waitForLoadState('load');
  out.left = (await (await page.request.get(BASE + '/api/auth/status')).json()).authenticated;
  await shot('step-away-left');
  console.log(JSON.stringify(out));
  await browser.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@pytest.fixture(scope="module")
def run(app_url, tmp_path_factory):  # noqa: F811
    script = tmp_path_factory.mktemp("limits-pw") / "limits.cjs"
    script.write_text(_SCRIPT, encoding="utf-8")
    shots = os.environ.get("PANTHEON_SHOTS", "")
    # The script is outside the checkout, so node is told where the packages are.
    packages = os.pathsep.join(p for p in (str(ROOT / "node_modules"), os.environ.get("NODE_PATH", "")) if p)
    proc = subprocess.run([NODE, str(script), app_url, shots], capture_output=True, text=True,
                          timeout=400, cwd=str(script.parent),
                          env=dict(os.environ, NODE_PATH=packages))
    assert proc.returncode == 0, proc.stderr[-4000:]
    return json.loads([ln for ln in proc.stdout.splitlines() if ln.strip()][-1])


def test_nothing_threw(run):
    assert run["errors"] == []


def test_a_new_token_says_the_day_it_stops(run):
    assert run["lasts"] == "90 days"
    assert "nightly script" in run["made"] and "works until" in run["made"]


def test_the_limit_is_an_admins_choice_and_asks_for_the_password(run):
    assert run["noPassword"] == "1440"
    assert run["saved"] == "Saved. Everyone starts from now."


def test_the_notice_comes_a_minute_before_and_its_button_keeps_the_person_in(run):
    assert run["early"] is False
    assert "you will be signed out in a minute" in run["notice"]
    assert run["after"] is False and run["stayed"] is True


def test_left_alone_the_page_signs_out_and_the_session_is_gone(run):
    assert run["left"] is False
