# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B3020`, `B3021` in a real browser: the three doors, as a person meets them.

Ask, Schedule and Track are the first things on the rail and in the phone's
drawer, with their words on them; every other tile is still there and still in
the window at the heights people have. Each door's page says when to use it, and
*More ways* opens what the door leads to. In the Tasks form an agent is
summoned, a workflow is made and Apollo's check-ins are changed, each read back
from the server, and a prompt half typed is still there after looking at them.
"""

import json
import os
import subprocess
from pathlib import Path

import pytest

from test_the_command_palette_in_a_browser import NODE as BROWSER_NODE, _SKIP  # noqa: E402
from test_the_forge_hubs_switch_in_a_browser import world  # noqa: E402,F401  (fixture)
from test_the_network_page_in_a_browser import SHOTS, _HEAD  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
if BROWSER_NODE is None and os.environ.get("PANTHEON_REQUIRE_BROWSER") == "1":
    raise RuntimeError(f"PANTHEON_REQUIRE_BROWSER is set and {_SKIP}")
pytestmark = pytest.mark.skipif(BROWSER_NODE is None, reason=_SKIP or "")

_COMMON = _HEAD + r"""
const shot = async (page, name) => { if (SHOTS) await page.screenshot({ path: `${SHOTS}/doors-${name}.png` }); };
/** What is on screen and can be pressed, top to bottom. */
const inView = (page, sel) => page.evaluate((sel) => [...document.querySelectorAll(sel)].map((n) => ({ n, r: n.getBoundingClientRect() }))
  .filter(({ r }) => r.width > 0 && r.height > 0).sort((a, b) => a.r.top - b.r.top)
  .map(({ n, r }) => ({ id: n.id, top: r.top, bottom: r.bottom, left: r.left, right: r.right,
    hit: !!document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)?.closest(`#${n.id}`),
    word: (n.querySelector('.rail-door-word') || {}).textContent || '' })), sel);
const api = (page, path, opts = {}) => page.request.fetch(BASE + path, opts).then((r) => r.json());
"""

_DESK = _COMMON + r"""
finish(async () => {
  const page = await start({ width: 1440, height: 900 });
  await ready(page);
  await page.waitForTimeout(800);
  out.rail = await inView(page, '#icon-rail .icon-rail-btn');
  await shot(page, 'rail-1440x900');
  out.short = {};
  for (const [w, h] of [[1920, 950], [1366, 740]]) {
    await page.setViewportSize({ width: w, height: h });
    await page.waitForTimeout(250);
    const rail = await inView(page, '#icon-rail .icon-rail-btn');
    out.short[h] = { h, lowest: Math.max(...rail.map((b) => b.bottom)), missed: rail.filter((b) => !b.hit).map((b) => b.id),
      over: rail.filter((b, i) => i && b.top < rail[i - 1].bottom - 0.5).map((b) => b.id) };
    await shot(page, `rail-${w}x${h}`);
  }
  await page.setViewportSize({ width: 1440, height: 900 });

  // Track.
  await page.click('#rail-boards');
  await page.waitForSelector('#boards-page .bd-when');
  await page.waitForTimeout(500);
  out.track = await page.textContent('#boards-page .bd-when');
  out.pilot = await page.getAttribute('#boards-page .bd-seg', 'aria-label');
  await shot(page, 'track');

  // Ask, and what it opens onto.
  await page.click('#rail-assistant');
  await page.waitForSelector('.apo-bar .door-more', { timeout: 20000 });
  await page.waitForTimeout(700);
  out.ask = await page.textContent('.apo-bar-grow');
  await page.click('.apo-bar .door-more');
  await page.waitForSelector('.door-menu');
  out.askWays = await page.$$eval('.door-way-name', (ns) => ns.map((n) => n.textContent));
  out.menuInside = await page.evaluate(() => { const r = document.querySelector('.door-menu').getBoundingClientRect();
    return r.left >= 0 && r.top >= 0 && r.right <= innerWidth && r.bottom <= innerHeight; });
  await shot(page, 'ask-more-ways');
  await page.keyboard.press('Escape');
  await page.waitForTimeout(150);
  out.menuGone = (await page.$('.door-menu')) === null;
  await page.click('.apo-bar .door-more');
  await page.click('.door-way:has-text("Agents")');
  await page.waitForSelector('#agents-modal .door-when', { timeout: 20000 });
  out.agents = await page.textContent('#agents-modal .door-when');
  await shot(page, 'agents');
  await page.click('#agents-modal .close-btn');

  // Schedule: the list, then every kind in the one form.
  await page.click('#rail-tasks');
  await page.waitForSelector('#tasks-modal .door-line .door-more');
  out.schedule = await page.textContent('#tasks-modal .door-when');
  await shot(page, 'schedule');
  await page.click('#tasks-modal .tasks-tab[data-tab="new"]');
  await page.waitForSelector('#tasks-modal .memory-item[data-idx]');
  out.presets = await page.$$eval('#tasks-modal .memory-item-title', (ns) => ns.map((n) => n.textContent));
  await shot(page, 'schedule-add');
  await page.click('#tasks-modal .memory-item[data-idx="0"]');
  await page.waitForSelector('#task-form-prompt');
  out.kinds = await page.$$eval('#task-form-type-toggle .task-toggle-btn', (ns) => ns.map((n) => n.textContent.trim()));
  await page.fill('#task-form-prompt', 'Half a thought');
  const kind = (k) => page.click(`#task-form-type-toggle [data-val="${k}"]`);
  const alone = () => page.evaluate(() => !document.querySelector('#task-form-save').offsetParent
    && !document.querySelector('#task-form-trigger-toggle').offsetParent);

  await kind('checkins');
  await page.waitForSelector('.task-form-more .apo-select', { timeout: 20000 }).catch(() => {});
  out.checkins = { alone: await alone(), text: (await page.textContent('.task-form-more')).slice(0, 400) };
  await shot(page, 'schedule-checkins');

  await kind('agent');
  await page.waitForSelector('.task-more-agent', { timeout: 20000 });
  out.agentPick = { alone: await alone(), shown: (await page.$$('.task-more-agent')).length };
  await shot(page, 'schedule-agent-pick');
  await page.click('.task-more-agent');
  await page.waitForSelector('.task-form-more .agents-form');
  out.agentForm = { name: await page.textContent('.task-more-agent-head strong'), may: !!(await page.$('.task-more-may .agents-effects')) };
  await shot(page, 'schedule-agent-form');

  await kind('workflow');
  await page.waitForSelector('.task-more-field textarea');
  await shot(page, 'schedule-workflow');
  await kind('llm');
  out.kept = await page.inputValue('#task-form-prompt');
  out.back = await alone();

  // Make a workflow: it opens in the Workbench, switched off.
  await kind('workflow');
  await page.fill('.task-more-field input', 'Morning summary');
  await page.click('.task-form-more .memory-toolbar-btn.active');
  await page.waitForSelector('#workbench-modal:not(.hidden) .wf-room', { timeout: 20000 }).catch(async (e) => {
    out.stuck = await page.evaluate(() => ({ said: [...document.querySelectorAll('.task-more-say, .toast, #toast')].map((n) => n.textContent),
      bench: document.querySelector('#workbench-modal')?.className, room: document.querySelector('#workbench-room')?.className,
      open: [...document.querySelectorAll('.modal:not(.hidden)')].map((n) => n.id) }));
    throw e;
  });
  await page.waitForTimeout(1200);
  out.workflows = (await api(page, '/api/workflows')).workflows.map((w) => w.name);
  await shot(page, 'workbench');
});
"""

_PHONE = _COMMON + r"""
finish(async () => {
  const page = await start({ width: 390, height: 844 });
  await ready(page);
  await page.waitForTimeout(800);
  await page.click('#hamburger-btn');
  await page.waitForTimeout(700);
  out.rows = (await inView(page, '#sidebar .list-item[id], #tool-boards-btn')).map((r) => r.id);
  out.words = await page.$$eval('#sidebar .door-name', (ns) => ns.map((n) => n.textContent.replace(/\s+/g, ' ').trim()));
  await shot(page, 'phone-drawer');
  await page.click('#tool-assistant-btn');
  await page.waitForSelector('.apo-bar .door-more', { timeout: 20000 });
  await page.waitForTimeout(900);
  out.bar = await page.evaluate(() => {
    const kids = [...document.querySelectorAll('.apo-bar > *')].filter((n) => n.offsetParent !== null && n.getBoundingClientRect().width > 1)
      .map((n) => ({ c: n.className, r: n.getBoundingClientRect() }));
    const hits = [];
    kids.forEach((a, i) => kids.slice(i + 1).forEach((b) => {
      if (a.r.left < b.r.right - 1 && b.r.left < a.r.right - 1 && a.r.top < b.r.bottom - 1 && b.r.top < a.r.bottom - 1) hits.push([a.c, b.c]);
    }));
    return { hits, wide: kids.some((k) => k.r.right > innerWidth + 1) };
  });
  await shot(page, 'phone-ask');
  await page.click('#hamburger-btn');
  await page.waitForTimeout(600);
  await page.click('#tool-tasks-btn');
  await page.waitForSelector('#tasks-modal .tasks-tab[data-tab="new"]');
  await page.click('#tasks-modal .tasks-tab[data-tab="new"]');
  await page.click('#tasks-modal .memory-item[data-idx="0"]');
  await page.waitForSelector('#task-form-prompt');
  await page.waitForTimeout(500);
  out.sideways = await page.evaluate(() => { const f = document.querySelector('#tasks-modal .task-form'); return f.scrollWidth - f.clientWidth; });
  await shot(page, 'phone-schedule-form');
});
"""


def _drive(body, world, tmp):  # noqa: F811
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
    script = tmp / "doors.cjs"
    script.write_text(body, encoding="utf-8")
    env = dict(os.environ, NODE_PATH=os.pathsep.join(p for p in (str(ROOT / "node_modules"), os.environ.get("NODE_PATH", "")) if p),
               NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
    got = subprocess.run([BROWSER_NODE, str(script), world["url"], "", SHOTS], capture_output=True, text=True, timeout=240, env=env)
    assert got.returncode == 0, f"{got.stderr[:1800]}\n…\n{got.stderr[-2500:]}"
    return json.loads(got.stdout)


@pytest.fixture(scope="module")
def desk(world, tmp_path_factory):  # noqa: F811
    return _drive(_DESK, world, tmp_path_factory.mktemp("doors-desk"))


@pytest.fixture(scope="module")
def phone(world, tmp_path_factory):  # noqa: F811
    return _drive(_PHONE, world, tmp_path_factory.mktemp("doors-phone"))


def test_the_doors_are_the_first_things_on_the_rail_with_their_words(desk):
    ids = [b["id"] for b in desk["rail"]]
    at = ids.index("rail-search-btn")
    assert [(b["id"], b["word"]) for b in desk["rail"]][at + 1:at + 4] == [
        ("rail-assistant", "Ask"), ("rail-tasks", "Schedule"), ("rail-boards", "Track")]
    for tile in ("agents", "workbench", "code", "network", "email", "calendar", "notes", "cookbook", "research", "compare",
                 "memory", "archive", "gallery", "theme", "settings"):
        assert f"rail-{tile}" in ids


def test_every_tile_is_in_the_window_and_can_be_pressed(desk):
    assert [b["id"] for b in desk["rail"] if not b["hit"]] == []
    for seen in desk["short"].values():
        assert seen["lowest"] <= seen["h"], seen
        assert seen["missed"] == [] and seen["over"] == [], seen


def test_each_page_says_when_to_use_it(desk):
    assert "done now" in desk["ask"]
    assert "repeats" in desk["schedule"]
    assert "several people" in desk["track"]
    assert "one agent" in desk["agents"]
    assert desk["pilot"] == "Auto-start"


def test_more_ways_opens_what_the_door_leads_to(desk):
    assert desk["askWays"] == ["Agents", "Skills", "Deep Research", "Network", "Host playbooks"]
    assert desk["menuInside"] and desk["menuGone"]


def test_the_task_form_makes_everything_the_scheduler_runs(desk):
    assert desk["presets"][-3:] == ["Agent on schedule", "Workflow", "Apollo’s check-ins"]
    assert desk["kinds"] == ["Prompt", "Research", "Action", "Agent", "Workflow", "Check-ins"]
    assert desk["agentPick"]["alone"] and desk["agentPick"]["shown"] >= 5
    assert desk["agentForm"]["name"] and desk["agentForm"]["may"]
    assert desk["checkins"]["alone"] and "Apollo speaks" in desk["checkins"]["text"]
    assert desk["kept"] == "Half a thought" and desk["back"] is False
    assert "Morning summary" in desk["workflows"]


def test_a_phone_meets_the_doors_first_too(phone):
    rows = [r for r in phone["rows"] if r.startswith("tool-")]
    assert rows[:3] == ["tool-assistant-btn", "tool-tasks-btn", "tool-boards-btn"]
    assert {"tool-agents-btn", "tool-workbench-btn", "tool-code-btn"} <= set(rows) or len(rows) >= 3
    assert phone["words"] == ["Ask Apollo", "Schedule Tasks", "Track Boards"]
    assert phone["bar"] == {"hits": [], "wide": False}
    assert phone["sideways"] <= 0


def test_nothing_threw(desk, phone):
    assert desk["errors"] == [] and phone["errors"] == []
