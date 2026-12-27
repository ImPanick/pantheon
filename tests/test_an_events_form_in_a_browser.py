# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2953`. The event form, opened and saved in the real app, in a zone whose clock changes.

What a person did not touch is not sent: a new title says nothing of the time,
the zone or the repeat rule. What they did touch is sent with the offset of
that day, not of today. Driven in headless Chromium against the app booted out
of process, with every save read as the server got it. Skipped, with the
reason, where node, `playwright` or its Chromium is missing.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from test_the_command_palette_in_a_browser import NODE as BROWSER_NODE, _SKIP  # noqa: E402
from test_the_forge_hubs_switch_in_a_browser import world  # noqa: E402,F401  (fixture)
from test_the_network_page_in_a_browser import _HEAD

ROOT = Path(__file__).resolve().parents[1]
if BROWSER_NODE is None and os.environ.get("PANTHEON_REQUIRE_BROWSER") == "1":
    raise RuntimeError(f"PANTHEON_REQUIRE_BROWSER is set and {_SKIP}")
pytestmark = pytest.mark.skipif(BROWSER_NODE is None, reason=_SKIP or "")

_FORM = _HEAD.replace("serviceWorkers: 'block'", "serviceWorkers: 'block', timezoneId: 'America/Anchorage'") + r"""
finish(async () => {
  const page = await start();
  const year = new Date().getUTCFullYear() + 1;
  const event = async (summary, month, more = {}) => {
    const r = await page.request.post(BASE + '/api/calendar/events', { data: {
      summary, dtstart: `${year}-${month}-06T18:00:00Z`, dtend: `${year}-${month}-06T19:00:00Z`, ...more } });
    return (await r.json()).uid;
  };
  const stored = async (uid) => {
    const r = await page.request.get(`${BASE}/api/calendar/events?start=${year}-01-01&end=${year + 1}-01-01`);
    const all = await r.json();
    return (all.events || all).find((e) => e.uid === uid || e.uid.startsWith(uid + '::'));
  };
  const summer = await event('Summer', '07'), winter = await event('Winter', '01');
  const odd = await event('Odd', '03', { rrule: 'FREQ=WEEKLY;INTERVAL=2' });
  await ready(page);
  const sent = [];
  page.on('request', (r) => { if (r.method() === 'PUT' && r.url().includes('/calendar/events/')) sent.push(JSON.parse(r.postData())); });
  const save = async (uid, month, fill) => {
    await page.evaluate(async (day) => (await import('/static/js/calendar.js')).openCalendarTo(day), `${year}-${month}-06`);
    await page.locator(`.cal-event-item[data-uid^="${uid}"]`).first().click();
    await page.waitForSelector('#cal-f-save', { state: 'attached' });
    await fill();
    const done = page.waitForResponse((r) => r.request().method() === 'PUT' && r.url().includes('/calendar/events/'));
    await page.evaluate(() => document.getElementById('cal-f-save').click());
    await done;
    return stored(uid);
  };
  const title = (t) => () => page.fill('#cal-f-sum', t);
  const hour = (a, b) => () => page.evaluate(([x, y]) => {
    document.getElementById('cal-f-start').value = x; document.getElementById('cal-f-end').value = y; }, [a, b]);
  out.titled = [await save(summer, '07', title('Summer again')), await save(winter, '01', title('Winter again')),
    await save(odd, '03', title('Odd again'))];
  out.sentForTitle = sent.splice(0).map((d) => Object.keys(d).filter((k) => ['dtstart', 'dtend', 'all_day'].includes(k)));
  out.moved = [await save(summer, '07', hour('11:00', '12:00')), await save(winter, '01', hour('11:00', '12:00'))];
  out.sentForHour = sent.map((d) => d.dtstart.slice(-6));
});
"""


def test_a_save_says_what_was_changed_in_the_offset_of_its_day(world, tmp_path):  # noqa: F811
    script = tmp_path / "form.cjs"
    script.write_text(_FORM, encoding="utf-8")
    env = dict(os.environ, NODE_PATH=os.pathsep.join(p for p in (str(ROOT / "node_modules"), os.environ.get("NODE_PATH", "")) if p),
               NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
    r = subprocess.run([BROWSER_NODE, str(script), world["url"], "", os.environ.get("PANTHEON_SHOTS", "")],
                       capture_output=True, text=True, timeout=240, env=env)
    assert r.returncode == 0, r.stderr[-3000:]
    out = json.loads(r.stdout)
    assert out["errors"] == []
    assert out["sentForTitle"] == [[], [], []]
    assert [e["summary"] for e in out["titled"]] == ["Summer again", "Winter again", "Odd again"]
    assert [e["dtstart"][10:16] for e in out["titled"]] == ["T18:00"] * 3, "a new title moved it"
    assert out["titled"][2]["rrule"] == "FREQ=WEEKLY;INTERVAL=2"
    # Eleven in the morning there is 19:00 UTC in July and 20:00 in January.
    assert out["sentForHour"] == ["-08:00", "-09:00"]
    assert [e["dtstart"][10:16] for e in out["moved"]] == ["T19:00", "T20:00"]
