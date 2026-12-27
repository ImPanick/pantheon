# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B3063`. A job on a host, seen as it goes in the real app: on the Network page's plan, in the
chat and in Settings, with its Stop. The answers of the server are written here; that they are
so is `test_a_job_on_a_host_is_followed_to_its_end.py`. Skipped, with the reason, where node,
`playwright` or its Chromium is missing."""
from __future__ import annotations

from test_the_forge_hubs_switch_in_a_browser import world  # noqa: E402,F401  (fixture)
from test_the_network_page_in_a_browser import _HEAD, _drive, pytestmark  # noqa: E402,F401

_JOB = _HEAD + r"""
finish(async () => {
  const page = await start();
  const now = new Date().toISOString();
  const thing = (id, name, at, kind, x, over = {}) => ({ id, name, address: at, at, port: null, kind, shown_kind: kind, inside: null, inside_names: [], links: [], x, y: 80,
    login: null, network: null, notes: '', url: null, seen: { state: 'up', said: 'It answers.', at: now }, ...over });
  const entries = [thing('n1', 'Edge gateway', '192.168.77.1', 'firewall', 0), thing('n2', 'Lab node', '172.16.9.4', 'hypervisor', 260, { host: 'lab-node', host_changes: true })];
  const packages = (n) => Array.from({ length: n }, (_, i) => `Setting up package-${i + 1} (1.${i}.2) ...`).join('\n') + '\n';
  const job = { id: 'a'.repeat(32), host: 'lab-node', command: 'sudo -n apt-get -y full-upgrade', state: 'running', plan: 'r1', step: 1, back: false, ran_for: 743, said: packages(18),
    words: '', asks: '', silent_for: 0, stopping: false, can_stop: true,
    stop_says: 'Stop this on “lab-node”? sudo -n apt-get -y full-upgrade\n\nStopped halfway, it can leave “lab-node” half changed. There is no way back in this plan.' };
  const step = (why, command) => ({ on: 'Lab node', id: 'n2', why, command, where: '', undo: '', note: '', tag: 'reversible' });
  const card = { kind: 'infra_plan', title: 'Bring the lab node up to date', logins: [], adds: [], checks: ['Lab node answers'], back: '',
    steps: [step('Install every update', job.command), step('Clear what is not needed any more', 'sudo -n apt-get -y autoremove')] };
  let live = { ...job };
  const plans = () => [{ id: 'r1', title: card.title, state: 'running', session_id: null, card, said: '', can_put_back: false, at: now,
    results: [{ step: 1, on: 'Lab node', ok: false, state: 'running', live }] }];
  await page.route('**/api/infrastructure', (r) => r.fulfill({ json: { entries, plans: plans(), suggestions: [], changes: [], logins: [], vault_locked: false, networks: [], learn: true } }));
  await page.route('**/api/infrastructure/plans', (r) => r.fulfill({ json: { plans: plans() } }));
  await page.route('**/api/hosts/jobs', (r) => r.fulfill({ json: { jobs: [live] } }));
  const stops = [];
  await page.route('**/api/hosts/jobs/*/stop', (r) => { stops.push(r.request().postData()); live = { ...live, stopping: true, can_stop: false, words: 'Stopping. It gets half a minute to end by itself.' };
    r.fulfill({ json: { job: live } }); });
  const shot = async (name) => { if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.png` }); };

  await page.emulateMedia({ colorScheme: 'dark' });
  await ready(page, '#/network');
  await page.waitForSelector('.net-plan .host-job');
  await page.waitForTimeout(700);
  const box = page.locator('.net-plan .host-job');
  await box.evaluate((n) => { n.dataset.same = 'yes'; });
  await page.waitForTimeout(200);
  await box.scrollIntoViewIfNeeded();
  await shot('job-running');
  live = { ...live, ran_for: 760, said: packages(24) };
  await page.waitForFunction(() => /package-24/.test(document.querySelector('.net-plan .host-job-said').textContent), null, { timeout: 8000 });
  out.live = { same: await box.getAttribute('data-same'), time: await box.locator('.host-job-time').textContent(),
    low: await box.locator('.host-job-said').evaluate((n) => n.scrollHeight - n.scrollTop - n.clientHeight < 24) };
  live = { ...live, ran_for: 800, asks: 'Continue? [y/N]', words: 'It looks like it waits for an answer: “Continue? [y/N]”. Nobody can answer there, so stop it, and ask for it in a way that asks nothing.' };
  await page.waitForSelector('.net-plan .host-job.is-waiting');
  await shot('job-asks');
  await page.click('.net-plan .host-job-stop');
  await page.waitForSelector('#styled-confirm-overlay');
  await page.waitForTimeout(300);
  out.asked = await page.locator('#styled-confirm-overlay').textContent();
  await shot('job-stop-asks');
  out.before = stops.length;
  await page.locator('#styled-confirm-overlay button', { hasText: 'Stop it' }).click();
  await page.waitForFunction(() => /stopping/.test(document.querySelector('.net-plan .host-job-time').textContent), null, { timeout: 8000 });
  out.stops = stops;

  // In a chat: the running card, folded as it is, shows it.
  live = { ...job };
  await page.goto(BASE + '/#/', { waitUntil: 'load' });
  await page.reload({ waitUntil: 'load' });
  await page.waitForFunction(() => window.__pantheonAppStarted === true, null, { timeout: 90000 });
  out.chat = await page.evaluate(async (j) => {
    const { startToolCard, drawToolProgress } = await import('/static/js/agentTurn.js');
    const wrap = document.createElement('div');
    wrap.className = 'agent-thread';
    document.getElementById('chat-history').appendChild(wrap);
    const node = startToolCard(wrap, { tool: 'infrastructure', command: 'Bring the lab node up to date', round: 1 });
    const { said, ...rest } = j;
    drawToolProgress(node, { elapsed_s: 743, tail: said, job: rest });
    await new Promise((r) => setTimeout(r, 400));
    drawToolProgress(node, { elapsed_s: 744, tail: said, job: { ...rest, ran_for: 744 } });
    await new Promise((r) => setTimeout(r, 200));
    const b = node.querySelector('.host-job'), at = b.getBoundingClientRect();
    return { one: node.querySelectorAll('.host-job').length, seen: at.height > 40 && at.width > 200, time: b.querySelector('.host-job-time').textContent };
  }, job);
  await shot('job-chat');

  await page.evaluate(async (s) => { (await import('/static/js/' + s)).open('hosts'); }, SETTINGS);
  await page.waitForSelector('#hosts-jobs .host-job');
  await page.waitForTimeout(400);
  out.settings = await page.locator('#hosts-jobs .host-job-on').textContent();
  await shot('job-settings');
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(400);
  out.phone = await page.evaluate(() => { const b = document.querySelector('#hosts-jobs .host-job'), r = b.getBoundingClientRect(); return r.left >= 0 && r.right <= window.innerWidth && b.scrollWidth <= b.clientWidth + 1; });
  await shot('job-phone');
});
"""


def test_a_job_is_watched_and_stopped_where_it_is_seen(world, tmp_path):  # noqa: F811
    out = _drive(world, tmp_path, _JOB)
    assert out["live"] == {"same": "yes", "time": "running, 12 min 40 s", "low": True}, "refreshed in place, at its newest line"
    assert "Stopped halfway, it can leave “lab-node” half changed. There is no way back in this plan." in out["asked"]
    assert out["before"] == 0 and out["stops"] == ['{"sure":true}']
    assert out["chat"] == {"one": 1, "seen": True, "time": "running, 12 min 24 s"}
    assert out["settings"] == "lab-node" and out["phone"]
