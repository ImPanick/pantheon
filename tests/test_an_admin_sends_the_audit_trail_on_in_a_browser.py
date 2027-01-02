# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2745`, `B2747` in a real browser: Settings, Audit trail.

The real app out of process and a real receiver in this one. An admin opens
the page, sees who did what and that the trails check out, types a log server
in, tests it, starts sending, sees the rows arrive and the line say so; then
the receiver breaks and the line says that. Somebody who is not an admin has
no such page.

Skipped, with the reason, where node, `playwright` or its Chromium is missing.
"""
from __future__ import annotations

import json
import os
import subprocess

import pytest

from test_the_audit_trail_reaches_a_siem import HttpServer, _lines
from test_the_command_palette_in_a_browser import NODE, ROOT, _SKIP, app_url  # noqa: F401

if NODE is None and os.environ.get("PANTHEON_REQUIRE_BROWSER") == "1":
    raise RuntimeError(f"PANTHEON_REQUIRE_BROWSER is set and {_SKIP}")
pytestmark = pytest.mark.skipif(NODE is None, reason=_SKIP or "")

_SCRIPT = r"""
const { chromium } = require('playwright');
const [BASE, HOOK, SHOTS] = process.argv.slice(2);
(async () => {
  const browser = await chromium.launch({ args: ['--no-sandbox'] });
  const out = { errors: [] };
  const as = async (name, viewport) => {
    const ctx = await browser.newContext({ viewport, serviceWorkers: 'block' });
    await ctx.addInitScript(() => {
      try { localStorage.setItem('pantheon-ui-visibility', JSON.stringify({ 'first-run-tours': false })); } catch (_) {}
    });
    const page = await ctx.newPage();
    page.on('pageerror', (e) => out.errors.push(`${name}: ${(e && e.message) || e}`));
    return page;
  };
  const page = await as('ada', { width: 1280, height: 1000 });
  const creds = { username: 'ada', password: 'ada-pass-1234' };
  await page.request.post(BASE + '/api/auth/setup', { data: creds });
  await page.request.post(BASE + '/api/auth/login', { data: { ...creds, remember: true } });
  await page.request.post(BASE + '/api/auth/users', { data: { username: 'bob', password: 'bob-pass-1234', is_admin: false } });
  await page.request.post(BASE + '/api/auth/login', { data: { username: '<b>eve</b>', password: 'x' } });
  await page.request.post(BASE + '/api/auth/settings', { data: { image_quality: 'high', brave_api_key: 'SECRET-KEY' } });

  const start = async (p) => {
    await p.goto(BASE + '/', { waitUntil: 'load' });
    await p.waitForFunction(() => window.__pantheonAppStarted === true, null, { timeout: 90000 });
    await p.evaluate(() => document.getElementById('rail-settings').click());
    await p.waitForSelector('#settings-modal:not(.hidden)', { timeout: 15000 });
  };
  const shot = async (name) => { if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.png` }); };
  await start(page);
  await page.click('#settings-modal [data-settings-tab="audit"]');
  await page.waitForSelector('#audit-body table', { timeout: 20000 });
  const table = () => page.evaluate(() => [...document.querySelectorAll('#audit-body tbody tr')]
    .map((tr) => [...tr.children].map((td) => td.textContent)));
  out.rows = await table();
  out.boldInTable = await page.evaluate(() => document.querySelectorAll('#audit-body tbody b').length);
  out.health = await page.evaluate(() => [...document.querySelectorAll('#audit-health > div')].map((d) => d.textContent));
  out.empty = await page.textContent('#audit-destinations');
  await shot('trail');
  await page.selectOption('#audit-outcome', 'failures');
  // An empty table between reads also satisfies every(). Wait for the
  // failed entry the fixture wrote before checking the entire result.
  await page.waitForSelector('#audit-body[aria-busy="false"] tbody tr.is-failure');
  await page.waitForFunction(() => [...document.querySelectorAll('#audit-body tbody tr')].every((tr) => tr.classList.contains('is-failure')));
  out.failures = await table();
  await page.selectOption('#audit-outcome', 'all');
  out.csv = (await (await page.request.get(BASE + '/api/admin/audit/trail.csv')).text()).split('\n')[0].trim();

  // Which fields each kind asks for.
  const shown = () => page.evaluate(() => [...document.querySelectorAll('[data-settings-panel="audit"] [id^="audit-dest-"]')]
    .filter((n) => ['INPUT', 'SELECT', 'TEXTAREA'].includes(n.tagName) && n.offsetParent).map((n) => n.id.replace('audit-dest-', '')));
  out.fields = {};
  for (const kind of ['syslog', 'splunk', 'elastic', 'otlp', 'webhook']) {
    await page.selectOption('#audit-dest-kind', kind);
    out.fields[kind] = await shown();
    if (kind === 'syslog') {
      await page.locator('#audit-form-title').scrollIntoViewIfNeeded();
      await shot('form-syslog');
      await page.selectOption('#audit-dest-transport', 'udp');
      out.udp = await page.textContent('#audit-dest-note');
      await page.selectOption('#audit-dest-transport', 'tls');
    }
  }
  const said = async () => {
    await page.waitForFunction(() => { const t = document.getElementById('audit-result').textContent; return t && t !== 'Sending…'; });
    return page.textContent('#audit-result');
  };
  await page.fill('#audit-dest-name', 'Log box');
  await page.fill('#audit-dest-address', HOOK);
  out.open = await page.textContent('#audit-dest-note');
  await page.fill('#audit-dest-secret', 'tok-1');
  await page.click('#audit-dest-test');
  out.tested = await said();
  await page.click('#audit-dest-save');
  await page.waitForSelector('#audit-destinations .git-host-row');
  out.saved = await said();
  out.secretBox = await page.inputValue('#audit-dest-secret');
  const line = () => page.textContent('#audit-destinations .telemetry-test-line');
  const until = async (word) => {
    for (let i = 0; i < 60; i += 1) {
      await page.click('#audit-refresh');
      await page.waitForTimeout(500);
      if ((await line()).includes(word)) break;
    }
    return line();
  };
  out.sent = await until('rows sent');
  // A long address in *What* wraps; it does not push *Detail* off the card.
  out.tableFits = await page.evaluate(() => { const b = document.getElementById('audit-body'); return b.scrollWidth <= b.clientWidth + 1; });
  await shot('sending');

  // The far end breaks.
  await page.request.post(HOOK + '/break');
  await page.request.post(BASE + '/api/auth/settings', { data: { image_quality: 'low' } });
  out.broken = await until('Not taking rows');
  await page.locator('#audit-destinations').scrollIntoViewIfNeeded();
  await shot('broken');
  // A test of the saved one says what it said.
  await page.click('#audit-destinations .git-host-replace');
  await page.waitForFunction(() => document.querySelector('#audit-destinations .telemetry-test-line').textContent.includes('HTTP 507'));
  out.retested = await line();
  // Edit fills the form, and never with the token.
  await page.click('#audit-destinations button:has-text("Edit")');
  out.edit = await page.evaluate(() => ({ title: document.getElementById('audit-form-title').textContent,
    name: document.getElementById('audit-dest-name').value, secret: document.getElementById('audit-dest-secret').value,
    hint: document.getElementById('audit-dest-secret').placeholder }));
  await page.click('#audit-dest-cancel');
  await page.click('#audit-destinations button:has-text("Turn off")');
  await page.waitForFunction(() => document.querySelector('#audit-destinations .telemetry-test-line').textContent.startsWith('Off.'));
  await page.click('#audit-destinations button:has-text("Remove")');
  await page.waitForSelector('#styled-confirm-ok', { state: 'visible', timeout: 10000 });
  out.asked = await page.textContent('#styled-confirm-msg');
  await page.keyboard.press('Escape');

  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(400);
  out.phone = await page.evaluate(() => { const p = document.querySelector('[data-settings-panel="audit"]'); return p.scrollWidth <= p.clientWidth + 1; });
  await shot('phone');

  const bob = await as('bob', { width: 1280, height: 900 });
  await bob.request.post(BASE + '/api/auth/login', { data: { username: 'bob', password: 'bob-pass-1234', remember: true } });
  await start(bob);
  out.bob = await bob.evaluate(() => { const t = document.querySelector('#settings-modal [data-settings-tab="audit"]'); return !!t && t.offsetParent !== null; });
  console.log(JSON.stringify(out));
  await browser.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@pytest.fixture(scope="module")
def receiver():
    state = {"broken": False}

    def answer(path, body):
        if path.endswith("/break"):
            state["broken"] = True
            return 200, b""
        return (507, b"disk full") if state["broken"] else (200, b'{"ok":true}')
    server = HttpServer(answer=answer)
    yield server
    server.stop()


@pytest.fixture(scope="module")
def run(app_url, receiver, tmp_path_factory):  # noqa: F811
    script = tmp_path_factory.mktemp("audit-pw") / "audit.cjs"
    script.write_text(_SCRIPT, encoding="utf-8")
    # The script is outside the checkout, so node is told where the packages are.
    packages = os.pathsep.join(p for p in (str(ROOT / "node_modules"), os.environ.get("NODE_PATH", "")) if p)
    proc = subprocess.run([NODE, str(script), app_url, receiver.base, os.environ.get("PANTHEON_SHOTS", "")],
                          capture_output=True, text=True, timeout=400, cwd=str(script.parent),
                          env=dict(os.environ, NODE_PATH=packages))
    assert proc.returncode == 0, proc.stderr[-4000:]
    return json.loads([ln for ln in proc.stdout.splitlines() if ln.strip()][-1])


def test_the_page_opens_without_an_error(run):
    assert run["errors"] == []


def test_an_admin_reads_who_did_what(run):
    by_what = {r[1]: r for r in run["rows"]}
    settings = by_what["settings_change"]
    assert settings[2] == "ada" and "image_quality: medium → high" in settings[5]
    assert "brave_api_key" in settings[5] and "SECRET-KEY" not in json.dumps(run)
    assert by_what["user_create"][3] in ("bob", "ada")
    assert run["csv"].startswith("id,ts,kind,action")


def test_a_name_somebody_signed_in_with_is_drawn_as_text(run):
    assert run["boldInTable"] == 0
    assert any(r[2] == "<b>eve</b>" and r[4] == "failed" for r in run["failures"])
    assert all(r[4] != "ok" for r in run["failures"])


def test_it_says_that_the_trails_check_out(run):
    assert len(run["health"]) == 4
    assert "rows check out, none changed or removed" in run["health"][0] and "kept 90 days" in run["health"][0]
    assert "kept 6 years" in run["health"][1]


def test_each_kind_asks_only_for_what_it_needs(run):
    f = run["fields"]
    assert f["syslog"] == ["name", "kind", "address", "transport", "format", "framing", "source", "start", "ca"]
    assert f["splunk"] == ["name", "kind", "address", "index", "source", "start", "secret", "ca"]
    assert f["elastic"] == ["name", "kind", "address", "index", "source", "start", "auth", "secret", "ca"]
    assert f["otlp"] == ["name", "kind", "address", "source", "start", "auth", "ca"]
    assert f["webhook"] == ["name", "kind", "address", "source", "start", "auth", "secret", "ca"]
    assert "rows can be lost" in run["udp"]
    assert "Not encrypted" in run["open"] and "the sign-in" in run["open"]


def test_a_test_says_what_came_back_and_sending_starts(run, receiver):
    assert "only copy is on this machine" in run["empty"]
    assert run["tested"] == 'Sent a test event to Log box: HTTP 200: {"ok":true}.'
    assert "Sending to “Log box” now" in run["saved"] and run["secretBox"] == ""
    assert "rows sent, nothing waiting" in run["sent"]
    posts = [(p, h, b) for p, h, b in receiver.asked if not p.endswith("/break")]
    assert all(h["Authorization"] == "Bearer tok-1" for _, h, _ in posts)
    assert _lines(posts[0][2])[0]["action"] == "forwarding_test"
    rows = [r for _, _, b in posts[1:] for r in _lines(b)]
    assert {"auth", "admin_audit"} <= {r["kind"] for r in rows}


def test_a_broken_far_end_is_said_in_its_own_words(run):
    assert "Not taking rows since" in run["broken"] and "HTTP 507: disk full" in run["broken"]
    assert "waiting, kept here until it does" in run["broken"]
    assert "HTTP 507: disk full" in run["retested"]


def test_editing_never_shows_the_token(run):
    assert run["edit"] == {"title": "Edit “Log box”", "name": "Log box", "secret": "",
                           "hint": "Blank keeps the one stored"}
    assert "forget its sign-in" in run["asked"]


def test_every_column_is_in_view_on_a_desktop(run):
    assert run["tableFits"] is True


def test_it_fits_a_phone(run):
    assert run["phone"] is True


def test_somebody_who_is_not_an_admin_has_no_such_page(run):
    assert run["bob"] is False
