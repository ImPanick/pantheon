# SPDX-License-Identifier: AGPL-3.0-or-later
"""`audit-P2-onboarding`. The settings walkthrough must consider BOTH the
viewer's permissions and what is already configured.

GPT-6.1's UX audit (2026-10-24): *"Restricted-user settings displayed 'Add a
model first' despite model-setup controls being unavailable to that user. A
configured model was already selectable."*

The fix lives in `_cmdTourSettings` (`slashCommands.js`): the opener and the
model-setup steps are built from `window._isAdmin` (model endpoints and AI
defaults are admin-managed) and `_hasConfiguredModels()`. A non-admin is never
pointed at controls they cannot use, and "Add a model first" is shown only when
no model is configured yet.

Verified by lifting the `_cmdTourSettings` body and running the step-building
head of it under node with the three relevant states, rather than asserting on
a grep — the control flow is the thing under test.
"""

import os
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

from test_the_command_palette_in_a_browser import NODE, _SKIP, app_url  # noqa: F401

if NODE is None and os.environ.get("PANTHEON_REQUIRE_BROWSER") == "1":
    raise RuntimeError(f"PANTHEON_REQUIRE_BROWSER is set and {_SKIP}")

_SRC = Path(__file__).resolve().parent.parent / "static" / "js" / "slashCommands.js"
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")


def _opener_and_model_steps(is_admin: bool, has_models: bool):
    """Run the real opener/modelSteps computation with these two states."""
    src = _SRC.read_text(encoding="utf-8")
    start = src.index("const canAddModels = !!window._isAdmin;")
    block = src[start:src.index("  const steps = [", start)]
    # Stub what the block reads: window._isAdmin and _hasConfiguredModels.
    js = textwrap.dedent(f"""
    const window = {{ _isAdmin: {str(is_admin).lower()} }};
    const _clickNav = () => {{}};
    async function _hasConfiguredModels() {{ return {str(has_models).lower()}; }}
    async function main() {{
      {block}
      console.log(JSON.stringify({{ opener, modelSteps: modelSteps.length }}));
    }}
    main();
    """)
    out = subprocess.run(["node", "--input-type=module", "-e", js],
                         capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    import json
    return json.loads(out.stdout.strip())


def test_a_restricted_user_is_not_told_to_add_a_model():
    got = _opener_and_model_steps(is_admin=False, has_models=True)
    assert "Add a model first" not in got["opener"]
    assert "managed by an admin" in got["opener"]
    assert got["modelSteps"] == 0, "a non-admin is never pointed at model-setup controls"


def test_a_restricted_user_with_no_model_still_is_not_pointed_at_controls():
    got = _opener_and_model_steps(is_admin=False, has_models=False)
    assert "Add a model first" not in got["opener"]
    assert got["modelSteps"] == 0


def test_an_admin_with_a_model_already_set_up_is_not_told_to_add_one():
    got = _opener_and_model_steps(is_admin=True, has_models=True)
    assert "Add a model first" not in got["opener"]
    assert "already have a model" in got["opener"]
    assert got["modelSteps"] > 0, "an admin still gets the model-setup walkthrough"


def test_an_admin_with_no_model_is_told_to_add_one():
    got = _opener_and_model_steps(is_admin=True, has_models=False)
    assert "Add a model first" in got["opener"]
    assert got["modelSteps"] > 0


# Exercise the served entry points with real logins, including a person without
# setup or machine access. Do not use an endpoint, send a chat or start a device.
_GUIDE = r"""
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const url = process.argv[2];
const person = username => ({username, password: require('node:crypto').randomUUID() + 'X9p'});
const admin = person('orchard'), member = person('sapling');
const card = 'dialog#tour-tooltip';
const invite = '#toast.show button:not(.toast-close-btn)';
const focus = (p, selector) => p.waitForFunction(s => document.activeElement.matches(s), selector);
const topic = (p, title) => p.waitForFunction(s =>
  document.querySelector('#tour-title')?.textContent === s, title);

(async () => {
  const browser = await chromium.launch();
  try {
    const setup = await browser.newContext();
    const post = async (path, data) => {
      const response = await setup.request.post(url + '/api/auth/' + path, {data});
      assert.ok(response.ok(), path + ' ' + response.status());
    };
    await post('setup', admin);
    await post('login', admin);
    await post('users', {...member, is_admin: false});
    const restricted = await setup.request.put(url + '/api/auth/users/sapling/privileges', {
      data: {can_use_agent: false, can_use_workstation: false, can_use_assistant: false,
             can_use_browser: false, can_use_documents: false, can_use_workbench: false}
    });
    assert.ok(restricted.ok());
    for (const who of [admin, member]) {
      const phone = who === member;
      const c = await browser.newContext({
        viewport: phone ? {width:320, height:660} : {width:1280, height:820},
        serviceWorkers: 'block', reducedMotion: 'reduce', hasTouch: phone, isMobile: phone
      });
      const login = await c.request.post(url + '/api/auth/login', {data: who});
      assert.ok(login.ok());
      await c.route('**/*', r => new URL(r.request().url()).origin === url ? r.continue() : r.abort());
      await c.addInitScript(() => localStorage.setItem('pantheon-hint-drag-to-snap-seen', '1'));
      const p = await c.newPage();
      p.setDefaultTimeout(20000);
      const failures = [];
      p.on('pageerror', e => failures.push(e.name));
      await p.goto(url, {waitUntil:'domcontentloaded'});
      await p.waitForFunction(() => window.__pantheonAppStarted === true, null, {timeout:60000});
      const welcome = p.locator('#welcome-tour');
      const input = p.locator('#message');
      if (!phone) await input.fill('Unsent draft');
      if (phone) await welcome.tap();
      else await welcome.press('Enter');
      await topic(p, 'Find your way');
      await focus(p, card + ' [data-act=next]');
      const titles = await p.locator(card + ' option').allTextContents();
      for (const title of ['Confidentiality', 'Network', 'New chat']) assert.ok(titles.includes(title));
      for (const title of ['Apollo', 'Boards', 'Workstation', 'Code', 'Mobile Emulator', 'Browser',
                           'Documents', 'Agent catalog', 'Connections', 'Admin settings']) {
        assert.equal(titles.includes(title), !phone, title);
      }
      const rect = await p.locator(card).boundingBox();
      assert.ok(rect.x >= 0 && rect.y >= 0 && rect.x + rect.width <= p.viewportSize().width);
      await p.keyboard.press('Tab');
      await focus(p, card + ' select');
      await p.keyboard.press('Shift+Tab');
      await focus(p, card + ' [data-act=next]');
      await p.keyboard.press('ArrowRight');
      await topic(p, 'Choose a model');
      assert.equal((await p.textContent('#tour-description')).includes('Add Models'), !phone);
      await p.selectOption(card + ' select', {label:'Confidentiality'});
      await topic(p, 'Confidentiality');
      await p.keyboard.press('Escape');
      await focus(p, '#welcome-tour');
      assert.equal(await input.inputValue(), phone ? '' : 'Unsent draft');
      assert.equal(await p.locator('.tour-anchor, #tour-tooltip').count(), 0);
      await input.fill('/tour');
      if (phone) await p.tap('.send-btn');
      else await input.press('Enter');
      await topic(p, 'Find your way');
      await p.keyboard.press('Escape');
      await focus(p, '#message');
      assert.equal(await input.inputValue(), '');
      if (!phone) {
        await p.click('#rail-settings');
        await p.waitForSelector(invite);
        assert.equal(await p.locator('#tour-tooltip').count(), 0);
        await p.click('#toast .toast-close-btn');
        await p.click('[data-settings-tab="appearance"]');
        await p.click('#set-start-tour');
        await topic(p, 'Find your way');
        await p.click(card + ' [data-act=skip]');
        await focus(p, '#set-start-tour');
        assert.ok(await p.isVisible('#settings-modal'));
      }
      assert.deepEqual(failures, []);
      await c.close();
    }
  } finally { await browser.close(); }
})().catch(e => { console.error(e.message); process.exitCode = 1; });
"""


@pytest.mark.skipif(NODE is None, reason=_SKIP or "")
def test_pantheon_tour_is_an_invitation_and_replays_for_the_signed_in_person(app_url):  # noqa: F811
    run = subprocess.run([NODE, "-", app_url], input=_GUIDE, text=True, capture_output=True, timeout=240)
    assert run.returncode == 0, run.stdout + run.stderr
