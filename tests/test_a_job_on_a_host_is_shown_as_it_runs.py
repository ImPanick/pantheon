# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B3063`. A job on a host is seen as it goes, on the chat's card, the plan's and Settings,
and is stopped only after the person heard what that can leave. The browser modules run here
in node, with just enough of a page to be read back."""
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
JOB = {"id": "a" * 32, "host": "node", "command": "apt-get -y upgrade", "state": "running", "plan": "p", "step": 1, "back": False, "ran_for": 754,
       "said": "Unpacking 12 of 40\n", "words": "", "asks": "", "silent_for": 0, "stopping": False, "can_stop": True,
       "stop_says": "Stop this on “node”? apt-get -y upgrade\n\nStopped halfway, it can leave “node” half changed. There is no way back in this plan."}
PAGE = r"""
class El {
  constructor(tag) { this.tag = tag; this.kids = []; this.own = ''; this.className = ''; this.on = {}; this.dataset = {}; this.hidden = false; this.disabled = false;
    this.scrollHeight = this.scrollTop = this.clientHeight = 0; this.wrote = 0; }
  set textContent(v) { this.own = String(v); this.kids = []; this.wrote += 1; }
  get textContent() { return this.own + this.kids.map((k) => (k.hidden ? '' : k.textContent)).join(''); }
  appendChild(k) { this.kids.push(k); k.up = this; return k; }
  append(...ks) { ks.forEach((k) => this.appendChild(typeof k === 'string' ? Object.assign(new El('#'), { own: k }) : k)); }
  insertBefore(k, at) { this.kids.splice(this.kids.indexOf(at), 0, k); k.up = this; return k; }
  remove() { this.up.kids.splice(this.up.kids.indexOf(this), 1); }
  setAttribute() {}
  addEventListener(n, f) { this.on[n] = f; }
  is(cls) { return this.className.split(' ').includes(cls); }
  get classList() { return { toggle: (c, yes) => { const all = new Set(this.className.split(' ')); if (yes) all.add(c); else all.delete(c); this.className = [...all].join(' '); } }; }
  querySelectorAll(sel) { const cls = sel.slice(1); return this.kids.flatMap((k) => [...(k.is(cls) ? [k] : []), ...k.querySelectorAll(sel)]); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
}
globalThis.document = { createElement: (t) => new El(t) };
globalThis.requestAnimationFrame = (f) => f();
globalThis.said = { asked: [], sent: [] };
const at = process.argv[1], job = JSON.parse(process.argv[2]), out = {};
const press = async (b) => { b.on.click({ stopPropagation() {} }); for (let i = 0; i < 8; i += 1) await new Promise((r) => setTimeout(r, 1)); };
"""


def _page(tmp_path, body, job=JOB, modules=("hostJob", "infraPlan")):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    for m in modules:
        shutil.copy(ROOT / "static/js" / f"{m}.js", tmp_path / f"{m}.js")
    (tmp_path / "package.json").write_text('{"type": "module"}')
    (tmp_path / "ui.js").write_text("export const styledConfirm = async (text, how) => { said.asked.push([text, how]); return said.yes; };")
    got = subprocess.run([node, "--input-type=module", "-e", PAGE + body + "\nconsole.log(JSON.stringify(out));", str(tmp_path), json.dumps(job)],
                         capture_output=True, text=True, timeout=30)
    assert got.returncode == 0, got.stderr[-2000:]
    return json.loads(got.stdout)


def test_it_is_refreshed_in_place_and_stop_asks_first(tmp_path):
    out = _page(tmp_path, r"""
    const { jobBox, refreshJob, drawJobs, ranFor } = await import(`${at}/hostJob.js`);
    out.times = [5, 754, 7500].map(ranFor);
    const box = jobBox(job), stop = box.querySelector('.host-job-stop'), says = box.querySelector('.host-job-said');
    out.first = box.textContent;
    const wrote = says.wrote;
    refreshJob(box, { ...job, ran_for: 755 });
    out.untouched = says.wrote === wrote && box.querySelector('.host-job-stop') === stop;
    says.scrollHeight = 500; says.clientHeight = 100;
    refreshJob(box, { ...job, said: 'more' }); const down = says.scrollTop;
    says.scrollTop = 40; says.on.scroll(); refreshJob(box, { ...job, said: 'even more' });
    out.scrolled = [down, says.scrollTop];
    refreshJob(box, { ...job, asks: 'Continue? [y/N]', words: 'It looks like it waits for an answer.' });
    out.asks = [box.is('is-waiting'), box.querySelector('.host-job-words').textContent];
    refreshJob(box, job);
    globalThis.fetch = async (path, how) => { said.sent.push([how.method, path, how.body]);
      return said.no ? { ok: false, json: async () => ({ detail: said.no }) } : { ok: true, json: async () => ({ job: { ...job, stopping: true } }) }; };
    said.yes = false; await press(stop); out.sentOnNo = said.sent.length;
    said.yes = true; said.no = '“node” does not answer now.'; await press(stop);
    out.refused = [box.querySelector('.host-job-words').textContent, stop.disabled];
    refreshJob(box, { ...job, ran_for: 756 }); out.still = box.querySelector('.host-job-words').textContent;
    said.no = ''; await press(stop);
    out.stopping = [box.querySelector('.host-job-time').textContent, stop.hidden, stop.disabled];
    Object.assign(out, said);
    const root = new El('div');
    drawJobs(root, [job, { ...job, id: 'b' }]); const kept = root.kids[1];
    drawJobs(root, [{ ...job, id: 'b' }, { ...job, id: 'c' }]);
    out.list = [root.kids.length, root.kids[0] === kept];
    """)
    assert out["times"] == ["5 s", "12 min 34 s", "2 h 5 min"]
    assert out["first"] == "noderunning, 12 min 34 sStopapt-get -y upgradeUnpacking 12 of 40"
    assert out["scrolled"] == [500, 40], "its newest line, unless the person reads further up"
    assert out["untouched"] and out["asks"] == [True, "It looks like it waits for an answer."]
    assert out["asked"][0][0] == "Stopped halfway, it can leave “node” half changed. There is no way back in this plan."
    assert out["asked"][0][1]["title"] == "Stop this on “node”? apt-get -y upgrade" and out["asked"][0][1]["focusCancel"]
    assert out["sentOnNo"] == 0 and out["sent"][0] == ["POST", f"/api/hosts/jobs/{'a' * 32}/stop", '{"sure":true}']
    assert out["refused"] == ["“node” does not answer now.", False] and out["still"] == "“node” does not answer now.", "a refusal stays to be read"
    assert out["stopping"] == ["stopping, 12 min 34 s", True, False] and out["list"] == [2, True]


def test_a_plans_card_shows_the_job_of_the_step_that_runs(tmp_path):
    out = _page(tmp_path, r"""
    const { planCard, stepState } = await import(`${at}/infraPlan.js`);
    const step = (on) => ({ on, id: on, command: 'apt-get -y upgrade', why: '', undo: '', note: '', tag: 'reversible', where: '' });
    const plan = (results, each) => ({ card: { ...(each ? { each } : {}), steps: (each || ['node', 'other']).map(step), checks: [] }, results });
    const live = (more = {}) => [{ step: 1, on: 'node', state: 'running', live: { ...job, ...more } }];
    out.words = [live(), live({ stopping: true }), live({ asks: 'x' }), live({ back: true }), [{ step: 1, state: 'done', back: 'running' }]].map((r) => stepState(plan(r), 1).word);
    out.boxes = planCard(plan(live())).querySelectorAll('.infra-plan-step').map((s) => s.querySelectorAll('.host-job').length);
    out.each = planCard(plan(live(), ['node', 'other', 'third'])).querySelectorAll('.host-job-on').map((s) => s.textContent);
    """)
    assert out["words"] == ["running", "stopping", "waits for an answer", "being put back", "being put back"]
    assert out["boxes"] == [1, 0] and out["each"] == ["node"]


def test_the_network_page_the_chat_and_settings_draw_it():
    js = {n: (ROOT / "static/js" / f"{n}.js").read_text() for n in ("networkRoom", "agentTurn", "hostsSettings")}
    assert "refreshUnder(parts.plan, jobs); return;" in js["networkRoom"] and "if (_going || _goes()) _watch();" in js["networkRoom"]
    assert "import('./hostJob.js').then(({ drawJobs }) => drawJobs(jobs, [{ ...json.job, said: json.tail || '' }]));" in js["agentTurn"]
    assert "'/api/hosts/jobs'" in js["hostsSettings"] and 'id="hosts-jobs"' in (ROOT / "static/index.html").read_text()


def test_the_routes_are_a_persons_and_ask_first(monkeypatch):
    from fastapi import HTTPException
    from routes import host_routes as R
    from src import auth_helpers, host_jobs as J, hosts as H
    asked = []

    async def stop(person, admin, job_id, *, sure):
        asked.append((person, admin, job_id, sure))
        if not sure:
            raise J.JobRefused("Stop this?", 409)
        return {"id": job_id, "stopping": True}
    monkeypatch.setattr(J, "stop", stop)
    monkeypatch.setattr(J, "going", lambda person, admin: [{"id": "j", "for": person}])

    monkeypatch.setattr(H, "may_use", lambda *a, **k: True)
    monkeypatch.setattr(auth_helpers, "get_current_user", lambda request: "ada")
    ends = {(next(iter(r.methods)), r.path): r.endpoint for r in R.setup_host_routes().routes}
    monkeypatch.setattr(auth_helpers, "request_is_a_person", lambda request: request.person)

    def post(body, person=True):
        async def sent():
            if body is None:
                raise ValueError("no body")
            return body
        return asyncio.run(ends["POST", "/api/hosts/jobs/{job_id}/stop"]("j", asked_by(json=sent, person=person)))

    def asked_by(**kw):
        return SimpleNamespace(state=SimpleNamespace(), app=SimpleNamespace(state=SimpleNamespace(auth_manager=None)), **kw)
    assert asyncio.run(ends["GET", "/api/hosts/jobs"](asked_by())) == {"jobs": [{"id": "j", "for": "ada"}]}
    for body in (None, {}, {"sure": "yes"}, ["sure"]):
        with pytest.raises(HTTPException) as no:
            post(body)
        assert (no.value.status_code, no.value.detail) == (409, "Stop this?")
    assert post({"sure": True}) == {"job": {"id": "j", "stopping": True}}
    asked.clear()
    with pytest.raises(HTTPException) as no:
        post({"sure": True}, person=False)
    assert no.value.status_code == 403 and not asked, "an agent's own token stops nothing"
