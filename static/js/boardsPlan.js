// SPDX-License-Identifier: AGPL-3.0-or-later
//
// boardsPlan.js — a board's plan on the page (`B2712`): the way of working a
// person picks, the line that says what sprint or phase is running, the Plan
// (epics, sprints or phases, the backlog), the Calendar, and an epic's part of
// the card drawer.
//
// It is part of the one board view (`boardsView.js`), which hands it a kit: its
// own small builders, the open board, and what to call when something changed.
// Nothing here is a second planner, and nothing is worked out here: what the
// words mean is `boardsPlanModel.js`, and what may happen is the server's
// (`src/boards/planning.py`).
//
// The owner is new to these words, and so is anyone who opens this for the
// first time. So each one carries a small "?" where it is first met, which
// opens one plain paragraph, and every control says what it does.
//
// Every word from the server is set as text; nothing here writes markup.

import * as PM from './boardsPlanModel.js';
import * as BM from './boardsModel.js';

const enc = encodeURIComponent;

export function createPlan(kit) {
  const { el, btn, icon, field, input, select, svg, ring, api, toast, fail } = kit;
  const view = () => kit.view();
  const editor = () => kit.editor();
  let month = PM.monthOf(PM.todayYmd());
  let dragId = '';
  let openWeek = '';          // the week whose hidden rows are shown, by its first day

  // ── words a newcomer can open ──────────────────────────────────────────

  /** A "?" beside a word; it opens what the word means under `host`. */
  function explain(term, host) {
    const b = el('button', 'bd-q', '?');
    b.type = 'button';
    b.setAttribute('aria-label', PM.ASKS[term]);
    b.setAttribute('aria-expanded', 'false');
    b.title = PM.TERMS[term];
    let said = null;
    b.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (said) { said.remove(); said = null; } else { said = el('p', 'bd-why', PM.TERMS[term]); host.after(said); }
      b.setAttribute('aria-expanded', said ? 'true' : 'false');
    });
    return b;
  }

  /** How a board is worked, as three choices that say what they mean. */
  function wayPicker(value, days) {
    const box = el('fieldset', 'bd-ways');
    box.appendChild(el('legend', 'bd-field-l', 'Way of working'));
    const len = select(PM.SPRINT_LENGTHS.map(([d, w]) => [String(d), w]), String(days || 14));
    if (!PM.SPRINT_LENGTHS.some(([d]) => d === Number(days || 14))) {
      const o = el('option', '', `${days} days`);
      o.value = String(days);
      o.selected = true;
      len.appendChild(o);
    }
    const lenField = field('A sprint lasts', len);
    const radios = PM.METHODS.map(([v, name, line]) => {
      const l = el('label', 'bd-way');
      const r = el('input', 'bd-way-r');
      r.type = 'radio';
      r.name = 'bd-way';
      r.value = v;
      r.checked = v === value;
      r.addEventListener('change', sync);
      const t = el('span', 'bd-way-t');
      t.appendChild(el('span', 'bd-way-n', name));
      t.appendChild(el('span', 'bd-way-l', line));
      l.appendChild(r);
      l.appendChild(t);
      box.appendChild(l);
      return r;
    });
    const picked = () => (radios.find((r) => r.checked) || { value: 'flow' }).value;
    function sync() {
      lenField.hidden = picked() !== 'agile';
      for (const r of radios) r.parentNode.classList.toggle('is-on', r.checked);
    }
    box.appendChild(lenField);
    sync();
    return { node: box, method: picked, days: () => Number(len.value) };
  }

  // ── changing the plan ──────────────────────────────────────────────────

  const here = () => enc(view().id);

  async function change(run, said) {
    try {
      const got = await run();
      await kit.changed();
      if (said) toast(typeof said === 'function' ? said(got) : said);
      return got;
    } catch (err) { fail(err); return null; }
  }

  function start(stage) {
    return change(() => api(`/api/boards/${here()}/stages/${enc(stage.id)}/start`, { method: 'POST', body: {} }), (got) => {
      const ends = ((got.stages || []).find((s) => s.id === stage.id) || {}).to;
      const wait = got.waiting ? ` ${got.waiting} more wait for room in Ready.` : '';
      return `${stage.name} is running until ${PM.dayWords(ends)}. ${got.ready} card${got.ready === 1 ? ' is' : 's are'} Ready.${wait}`;
    });
  }

  const _finished = (stage) => (got) => {
    const f = got.finished || {};
    if (f.opened) return `${stage.name} is finished. ${f.next} is open.`;
    const left = f.carried ? ` ${f.carried} went on.` : '';
    return `${stage.name} is finished: ${f.summary.done} of ${f.summary.total} done.${left}`;
  };

  function finish(stage) {
    const left = stage.total - stage.done;
    if (stage.kind === 'phase' || !left) {
      return change(() => api(`/api/boards/${here()}/stages/${enc(stage.id)}/finish`, { method: 'POST', body: {} }), _finished(stage));
    }
    const next = PM.nextPlanned(view());
    let where;
    kit.dialog(`Finish ${stage.name}`, (b) => {
      b.appendChild(el('p', 'bd-iss-lead', `${stage.done} of ${stage.total} cards are done. The ${left === 1 ? 'one' : left} left ${left === 1 ? 'keeps its' : 'keep their'} place on the board.`));
      where = select([['next', `Move to ${next ? next.name : 'a new sprint'}`], ['backlog', 'Put back in the backlog']], 'next');
      b.appendChild(field('What is left', where));
    }, async () => {
      const got = await api(`/api/boards/${here()}/stages/${enc(stage.id)}/finish`, { method: 'POST', body: { carry: where.value } });
      await kit.changed();
      toast(_finished(stage)(got));
      return true;
    }, `Finish ${stage.name}`);
    return null;
  }

  function editStage(stage) {
    const word = PM.stageWord(view());
    const isNew = !stage;
    let nm; let goal; let days; let from; let to;
    kit.dialog(isNew ? `New ${word}` : stage.name, (b) => {
      nm = input('text', isNew ? '' : stage.name, { maxlength: 80, placeholder: word === 'sprint' ? `Sprint ${PM.stagesOf(view()).length + 1}` : 'Security review' });
      goal = input('textarea', isNew ? '' : stage.goal || '', { rows: 2, maxlength: 2000, placeholder: word === 'sprint' ? 'What will be true when it ends? "Anyone can sign in."' : 'What has to be true before the next phase opens?' });
      b.appendChild(field('Name', nm));
      const gf = field('Goal', goal);
      gf.appendChild(el('span', 'bd-hint', 'Apollo and the agents read this when they work its cards.'));
      b.appendChild(gf);
      if (isNew || stage.state === 'planned') {
        const row = el('div', 'bd-two');
        days = input('number', isNew ? (word === 'sprint' ? view().sprint_days : 7) : stage.days, { min: 1, max: 366 });
        from = input('date', isNew ? '' : stage.starts_on || '');
        row.appendChild(field('Days', days));
        row.appendChild(field('Starts (optional)', from));
        b.appendChild(row);
        b.appendChild(el('span', 'bd-hint', `With no start day it follows the ${word} before it.`));
      } else if (stage.state === 'active') {
        to = input('date', stage.ends_on || stage.to);
        b.appendChild(field('Last day', to));
      }
      if (!isNew && stage.state === 'planned') {
        const x = btn('is-ghost is-small', `Remove this ${word}`, async () => {
          x.disabled = true;
          if (await change(() => api(`/api/boards/${here()}/stages/${enc(stage.id)}`, { method: 'DELETE' }), `${stage.name} is gone. Its cards are in the backlog.`)) kit.closeDialog();
          x.disabled = false;
        });
        b.appendChild(x);
      }
    }, async () => {
      if (isNew) {
        await api(`/api/boards/${here()}/stages`, { method: 'POST', body: {
          name: nm.value.trim() || null, goal: goal.value.trim() || null, days: Number(days.value) || null, starts_on: from.value || null,
        } });
      } else {
        const f = {};
        if (nm.value.trim() && nm.value.trim() !== stage.name) f.name = nm.value.trim();
        if (goal.value.trim() !== (stage.goal || '')) f.goal = goal.value.trim();
        if (days && Number(days.value) !== stage.days) f.days = Number(days.value);
        if (from && (from.value || null) !== (stage.starts_on || null)) f.starts_on = from.value || null;
        if (to && to.value && to.value !== stage.ends_on) f.ends_on = to.value;
        if (Object.keys(f).length) await api(`/api/boards/${here()}/stages/${enc(stage.id)}`, { method: 'PATCH', body: f });
      }
      await kit.changed();
      return true;
    }, isNew ? `Add the ${word}` : 'Save');
  }

  function newEpic() {
    let t; let why; let list; let ask;
    kit.dialog('New epic', (b) => {
      b.appendChild(el('p', 'bd-iss-lead', PM.TERMS.epic));
      t = input('text', '', { maxlength: 160, placeholder: 'People can sign in', required: 'required' });
      why = input('textarea', '', { rows: 2, maxlength: 20000, placeholder: 'Who is it for, and what changes for them?' });
      list = input('textarea', '', { rows: 4, placeholder: 'Sign in with a password\nReset a password\nSign out everywhere' });
      b.appendChild(field('The goal', t));
      b.appendChild(field('Why', why));
      const lf = field('Stories, one a line (optional)', list);
      lf.appendChild(el('span', 'bd-hint', 'You can add and change them later.'));
      b.appendChild(lf);
      const l = el('label', 'bd-ask-apollo');
      ask = el('input', 'bd-tick');
      ask.type = 'checkbox';
      l.appendChild(ask);
      l.appendChild(el('span', '', 'Have Apollo plan it: it writes the stories, their size and their order, and you say yes before anything is used.'));
      b.appendChild(l);
      setTimeout(() => t.focus(), 0);
    }, async () => {
      const id = view().id;
      const epic = await api(`/api/boards/${enc(id)}/cards`, { method: 'POST', body: { title: t.value.trim(), body: why.value.trim() || null, kind: 'epic' } });
      for (const line of PM.lines(list.value)) {
        // One after another: each takes the next number, in the order typed.
        await api(`/api/boards/${enc(id)}/cards`, { method: 'POST', body: { title: line, kind: 'story', parent: epic.id } });
      }
      if (ask.checked) await planIt(epic);
      await kit.changed();
      kit.openCard(epic.id);
      return true;
    }, 'Make it');
  }

  async function planIt(epic) {
    const got = await api(`/api/boards/cards/${enc(epic.id)}/delegate`, { method: 'POST', body: {} });
    toast(got.started === false ? (got.why || 'Apollo has it, but it has not started.') : 'Apollo is planning it. The stories come back here for your yes.');
    return got;
  }

  // ── the line over the board ────────────────────────────────────────────

  function meter(s, cls = '') {
    const got = PM.sum(s);
    const m = el('span', `bd-meter ${cls}`.trim());
    const fill = el('span', 'bd-meter-fill');
    fill.style.width = `${Math.round(got.share * 100)}%`;
    m.appendChild(fill);
    m.setAttribute('role', 'img');
    m.setAttribute('aria-label', `${got.words}${got.points ? `, ${got.points}` : ''}`);
    return m;
  }

  /** What is running, how far along, and the one thing to press. */
  function drawNow(host, layout) {
    host.replaceChildren();
    const v = view();
    const n = PM.nowLine(v);
    const plans = PM.epics(v).filter((e) => e.epic && e.epic.state === 'draft');
    for (const e of plans.slice(0, 3)) {
      const row = el('div', 'bd-now-plan');
      row.appendChild(icon('spark'));
      row.appendChild(el('span', 'bd-now-plan-t', `${e.ref} ${e.title}: a plan of ${e.epic.total} stor${e.epic.total === 1 ? 'y' : 'ies'} waits for your yes.`));
      row.appendChild(btn('is-small', 'Look at it', () => kit.openCard(e.id)));
      host.appendChild(row);
    }
    if (n && layout !== 'plan') {
      const box = el('section', `bd-now${n.late ? ' is-late' : ''}${n.ready ? ' is-ready' : ''}`);
      const word = PM.stageWord(v);
      box.setAttribute('aria-label', word === 'sprint' ? 'The sprint' : 'The phase');
      const row = el('div', 'bd-now-row');
      const t = el('div', 'bd-now-t');
      t.appendChild(el('h3', 'bd-now-n', n.title));
      t.appendChild(explain(word, box));
      if (n.when) t.appendChild(el('span', `bd-now-when${n.late ? ' is-late' : ''}`, n.when));
      row.appendChild(t);
      if (n.stage && n.stage.total) {
        const p = el('div', 'bd-now-p');
        p.appendChild(meter(n.stage));
        p.appendChild(el('span', 'bd-now-sum', n.sum.points ? `${n.sum.words} · ${n.sum.points}` : n.sum.words));
        row.appendChild(p);
      }
      if (n.act && (editor() || n.act.do === 'plan')) {
        const b = btn(n.ready || n.act.do === 'start' ? 'is-primary is-small' : 'is-small', n.act.words, async () => {
          if (n.act.do === 'plan') { kit.showPlan(); return; }
          b.disabled = true;
          await (n.act.do === 'start' ? start(n.stage) : finish(n.stage));
          b.disabled = false;
        });
        row.appendChild(b);
      }
      box.appendChild(row);
      if (n.goal) box.appendChild(el('p', 'bd-now-goal', n.goal));
      if (n.note) box.appendChild(el('p', 'bd-now-note', n.note));
      host.appendChild(box);
    }
    host.hidden = !host.childNodes.length;
  }

  // ── the Plan ───────────────────────────────────────────────────────────

  function epicTile(e) {
    const s = e.epic || {};
    const b = el('button', `bd-epic is-${s.state || 'empty'}`);
    b.type = 'button';
    b.dataset.epicId = e.id;
    const top = el('span', 'bd-epic-top');
    top.appendChild(el('span', 'bd-ref', e.ref));
    top.appendChild(el('span', 'bd-epic-s', PM.epicWords(s)));
    b.appendChild(top);
    b.appendChild(el('span', 'bd-epic-t', e.title));
    b.appendChild(meter(s));
    b.addEventListener('click', () => kit.openCard(e.id));
    return b;
  }

  function drawEpics() {
    const v = view();
    const all = PM.epics(v);
    const box = el('section', 'bd-epics');
    const h = el('header', 'bd-plan-h');
    h.appendChild(el('h3', 'bd-plan-t', 'Epics'));
    h.appendChild(explain('epic', h));
    if (editor()) h.appendChild(btn('is-small', 'New epic', newEpic, { icon: 'plus' }));
    box.appendChild(h);
    if (!all.length) {
      box.appendChild(el('p', 'bd-plan-none', 'No epics yet. Name a big goal and break it into stories, or let Apollo do the breaking down.'));
      return box;
    }
    const row = el('div', 'bd-epic-row');
    for (const e of all) row.appendChild(epicTile(e));
    box.appendChild(row);
    return box;
  }

  function drawTimeline() {
    const v = view();
    const tl = PM.timeline(v);
    if (!tl) return null;
    const box = el('section', 'bd-tl');
    box.setAttribute('aria-label', `Timeline, ${PM.dayWords(tl.from)} to ${PM.dayWords(tl.to)}`);
    for (const r of tl.rows) {
      const row = el('div', 'bd-tl-row');
      row.appendChild(el('span', 'bd-tl-n', r.stage.name));
      const track = el('span', 'bd-tl-track');
      const bar = el('span', `bd-tl-bar is-${r.stage.state}${r.stage.late_days ? ' is-late' : ''}`);
      bar.style.left = `${r.left}%`;
      bar.style.width = `${r.width}%`;
      const fill = el('span', 'bd-tl-fill');
      fill.style.width = `${Math.round(PM.sum(r.stage).share * 100)}%`;
      bar.appendChild(fill);
      bar.title = `${r.stage.name}: ${PM.dayWords(r.stage.from)} to ${PM.dayWords(r.stage.to)}, ${PM.sum(r.stage).words.toLowerCase()}`;
      track.appendChild(bar);
      if (tl.today !== null) {
        const now = el('span', 'bd-tl-now');
        now.style.left = `${tl.today}%`;
        track.appendChild(now);
      }
      row.appendChild(track);
      row.appendChild(el('span', 'bd-tl-d', PM.dayWords(r.stage.to)));
      box.appendChild(row);
    }
    return box;
  }

  function drawBurn(stage) {
    const d = PM.burndown(stage);
    if (!d) return null;
    const box = el('figure', 'bd-burn');
    const cap = el('figcaption', 'bd-burn-c');
    cap.appendChild(el('span', '', `${d.last.left} ${d.unit} left`));
    cap.appendChild(explain('burndown', cap));
    const g = svg('svg', { viewBox: '-4 -6 248 76', class: 'bd-burn-g', role: 'img', 'aria-label': `What was left each day: ${d.line.map((p) => `${PM.dayWords(p.day)} ${p.left}`).join(', ')}` });
    g.appendChild(svg('line', { class: 'bd-burn-base', x1: 0, y1: 64, x2: 240, y2: 64 }));
    g.appendChild(svg('line', { class: 'bd-burn-even', x1: d.even[0].x, y1: d.even[0].y, x2: d.even[1].x, y2: d.even[1].y }));
    g.appendChild(svg('polyline', { class: 'bd-burn-line', points: d.line.map((p) => `${p.x},${p.y}`).join(' ') }));
    for (const p of d.line) {
      const hit = svg('circle', { class: `bd-burn-dot${p === d.last ? ' is-last' : ''}`, cx: p.x, cy: p.y, r: p === d.last ? 4 : 6 });
      const t = svg('title', {});
      t.textContent = `${PM.dayWords(p.day)}: ${p.left} ${d.unit} left`;
      hit.appendChild(t);
      g.appendChild(hit);
    }
    box.appendChild(g);
    box.appendChild(cap);
    return box;
  }

  function cardRow(c, sec) {
    const v = view();
    const p = BM.progress(c, v);
    const r = el('article', 'bd-prow');
    r.dataset.cardId = c.id;
    r.dataset.priority = c.priority || 'none';
    r.tabIndex = 0;
    r.setAttribute('role', 'button');
    r.setAttribute('aria-label', `${c.ref}: ${c.title}. ${p.words}`);
    const mark = ring(p, 'bd-prow-ring');
    mark.title = p.words;
    r.appendChild(mark);
    r.appendChild(el('span', 'bd-ref', c.ref));
    r.appendChild(el('span', 'bd-prow-t', c.title));
    const e = sec.kind === 'epic' ? null : PM.epicOf(c, v);
    if (e) r.appendChild(chip(e));
    if (c.due) {
      const d = BM.dueWords(c.due);
      if (d) r.appendChild(el('span', `bd-prow-d${d.late && c.column !== 'done' ? ' is-late' : ''}`, d.text));
    }
    if (c.points !== null && c.points !== undefined) r.appendChild(points(c));
    r.appendChild(el('span', 'bd-prow-c', kit.words(c.column)));
    r.addEventListener('click', () => kit.openCard(c.id));
    r.addEventListener('keydown', (ev) => {
      if (ev.target === r && (ev.key === 'Enter' || ev.key === ' ')) { ev.preventDefault(); kit.openCard(c.id); }
    });
    if (editor()) {
      r.draggable = true;
      r.addEventListener('dragstart', (ev) => {
        dragId = c.id;
        r.classList.add('is-dragging');
        try { ev.dataTransfer.setData('text/plain', c.id); ev.dataTransfer.effectAllowed = 'move'; } catch (_) { /* no data transfer */ }
      });
      r.addEventListener('dragend', () => { dragId = ''; r.classList.remove('is-dragging'); });
    }
    return r;
  }

  function points(c) {
    const p = el('span', 'bd-pts', String(c.points));
    p.title = `${c.points} point${c.points === 1 ? '' : 's'}`;
    return p;
  }

  /** The epic a card belongs to, by its name. */
  function chip(e) {
    const x = el('span', 'bd-epic-chip', e.title);
    x.title = `Part of ${e.ref} ${e.title}`;
    return x;
  }

  /** A place cards can be put: it lights when a card is over it, once. */
  function takes(node, put) {
    let depth = 0;
    node.addEventListener('dragenter', (e) => { if (!dragId) return; e.preventDefault(); depth += 1; if (depth === 1) node.classList.add('is-target'); });
    node.addEventListener('dragover', (e) => { if (dragId) e.preventDefault(); });
    node.addEventListener('dragleave', () => { if (!dragId) return; depth -= 1; if (depth <= 0) { depth = 0; node.classList.remove('is-target'); } });
    node.addEventListener('drop', (e) => {
      if (!dragId) return;
      e.preventDefault();
      const id = dragId;
      dragId = '';
      depth = 0;
      node.classList.remove('is-target');
      put(id);
    });
  }

  function addTo(sec, body) {
    const had = body.querySelector('.bd-quick');
    if (had) { had.querySelector('input').focus(); return; }
    const f = el('form', 'bd-quick bd-plan-quick');
    const t = input('text', '', { maxlength: 160, placeholder: 'What needs doing?', 'aria-label': 'New card title' });
    f.appendChild(t);
    f.appendChild(btn('is-primary is-small', 'Add', null, { type: 'submit' }));
    f.appendChild(btn('is-ghost is-small', 'Cancel', () => f.remove()));
    t.addEventListener('keydown', (e) => { if (e.key === 'Escape') f.remove(); });
    f.addEventListener('submit', async (e) => {
      e.preventDefault();
      const title = t.value.trim();
      if (!title) { t.focus(); return; }
      t.disabled = true;
      const where = sec.kind === 'epic' ? { parent: sec.epic.id, kind: 'story' } : sec.stage ? { stage: sec.stage.id } : {};
      const got = await change(() => api(`/api/boards/${here()}/cards`, { method: 'POST', body: { title, ...where } }));
      if (!got) t.disabled = false;
    });
    body.prepend(f);
    t.focus();
  }

  function drawSection(sec) {
    const v = view();
    const s = sec.stage;
    const box = el('section', `bd-sec is-${s ? s.state : sec.kind}${s && s.late_days ? ' is-late' : ''}`);
    box.dataset.sec = sec.id;
    const h = el('header', 'bd-sec-h');
    const t = el('div', 'bd-sec-n');
    t.appendChild(el('h3', 'bd-sec-t', sec.title));
    if (sec.kind === 'backlog' && PM.stageWord(v) === 'sprint') t.appendChild(explain('backlog', h));
    if (s) {
      t.appendChild(el('span', `bd-sec-s is-${s.state}`, { planned: 'Planned', active: 'Running', done: 'Finished' }[s.state]));
      t.appendChild(el('span', `bd-now-when${s.late_days ? ' is-late' : ''}`, PM.whenWords(s)));
    }
    if (sec.kind === 'epic') t.appendChild(el('span', 'bd-now-when', PM.epicWords(sec.epic.epic)));
    h.appendChild(t);
    if (s && s.total) {
      const p = el('div', 'bd-now-p');
      p.appendChild(meter(s));
      const got = PM.sum(s);
      p.appendChild(el('span', 'bd-now-sum', got.points ? `${got.words} · ${got.points}` : got.words));
      h.appendChild(p);
    }
    const body = el('div', 'bd-sec-b');
    if (editor()) {
      const acts = el('div', 'bd-acts');
      if (sec.into) acts.appendChild(btn('is-icon is-small', '', () => addTo(sec, body), { icon: 'plus', label: `Add a card to ${sec.title}` }));
      if (s && s.state !== 'done') acts.appendChild(btn('is-ghost is-small', 'Edit', () => editStage(s)));
      if (sec.kind === 'epic') acts.appendChild(btn('is-ghost is-small', 'Open', () => kit.openCard(sec.epic.id)));
      if (s && s.state === 'planned' && !PM.running(v) && PM.nextPlanned(v) === s) acts.appendChild(btn('is-primary is-small', `Start ${s.name}`, () => start(s)));
      if (s && s.state === 'active' && (s.kind === 'sprint' || s.done === s.total)) acts.appendChild(btn(s.done === s.total && s.total ? 'is-primary is-small' : 'is-small', `Finish ${s.name}`, () => finish(s)));
      h.appendChild(acts);
    }
    box.appendChild(h);
    if (s && s.goal) box.appendChild(el('p', 'bd-now-goal', s.goal));
    const pace = PM.paceNote(s, v);
    if (pace) box.appendChild(el('p', 'bd-now-note', pace));
    if (s && s.state === 'active' && s.kind === 'sprint') {
      const chart = drawBurn(s);
      if (chart) box.appendChild(chart);
    }
    const show = s && s.state === 'done' ? [] : sec.cards;
    for (const c of show) body.appendChild(cardRow(c, sec));
    if (!sec.cards.length) {
      body.appendChild(el('p', 'bd-plan-none', kit.filter() ? 'Nothing matches.'
        : s ? (editor() ? 'Drag cards here, or add one.' : 'No cards yet.')
          : sec.kind === 'backlog' ? 'Nothing waiting.' : 'No cards yet.'));
    }
    if (s && s.state === 'done' && sec.cards.length) {
      // What a finished one held is a record, so it is folded.
      const d = el('details', 'bd-sec-old');
      d.appendChild(el('summary', '', `${sec.cards.length} card${sec.cards.length === 1 ? '' : 's'}`));
      for (const c of sec.cards) d.appendChild(cardRow(c, sec));
      body.appendChild(d);
    }
    box.appendChild(body);
    if (editor() && sec.into) {
      takes(box, (id) => {
        const c = (v.cards || []).find((x) => x.id === id);
        if (!c || Object.entries(sec.into).every(([k, val]) => (c[k] || null) === val)) return;
        change(() => api(`/api/boards/cards/${enc(id)}`, { method: 'PATCH', body: sec.into }));
      });
    }
    return box;
  }

  function drawPlan(host) {
    const v = view();
    const top = host.scrollTop;
    host.replaceChildren();
    host.appendChild(drawEpics());
    const word = PM.stageWord(v);
    if (word) {
      const h = el('header', 'bd-plan-h');
      h.appendChild(el('h3', 'bd-plan-t', word === 'sprint' ? 'Sprints' : 'Phases'));
      h.appendChild(explain(word, h));
      if (editor()) h.appendChild(btn('is-small', `New ${word}`, () => editStage(null), { icon: 'plus' }));
      host.appendChild(h);
      const tl = drawTimeline();
      if (tl) host.appendChild(tl);
    }
    for (const s of PM.sections(v, kit.keep)) host.appendChild(drawSection(s));
    host.scrollTop = top;
  }

  // ── the Calendar ───────────────────────────────────────────────────────

  function drawCalendar(host) {
    const v = view();
    let sunday = false;
    try { sunday = localStorage.getItem('cal-week-start') === 'sun'; } catch (_) { /* storage blocked: the Calendar's own default */ }
    const items = PM.dated(v, kit.keep);
    host.replaceChildren();
    const h = el('header', 'bd-cal-h');
    h.appendChild(el('h3', 'bd-plan-t', PM.monthWords(month)));
    const nav = el('div', 'bd-acts');
    const go = (m) => { month = m; drawCalendar(host); };
    nav.appendChild(btn('is-icon is-small', '', () => go(PM.stepMonth(month, -1)), { icon: 'back', label: 'The month before' }));
    nav.appendChild(btn('is-small', 'Today', () => go(PM.monthOf(PM.todayYmd()))));
    nav.appendChild(btn('is-icon is-small', '', () => go(PM.stepMonth(month, 1)), { icon: 'next', label: 'The month after' }));
    h.appendChild(nav);
    host.appendChild(h);
    if (!items.length) host.appendChild(el('p', 'bd-plan-none', 'Nothing has a date yet. Open a card and give it a due day, and it shows here. Drag it to another day to move it.'));
    const grid = el('div', 'bd-cal');
    const names = sunday ? ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'] : ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
    const head = el('div', 'bd-cal-names');
    for (const n of names) head.appendChild(el('span', '', n));
    grid.appendChild(head);
    const short = PM.weeks(items, month, { sunday });
    const full = openWeek ? PM.weeks(items, month, { sunday, rows: 99 }) : short;
    short.forEach((w0, i) => {
      const w = w0.days[0].day === openWeek ? full[i] : w0;
      const week = el('div', 'bd-cal-w');
      week.style.setProperty('--bd-slots', String(Math.max(2, w.slots)));
      w.days.forEach((d, col) => {
        const cell = el('div', `bd-cal-d${d.inside ? '' : ' is-out'}${d.today ? ' is-today' : ''}`);
        cell.style.gridColumn = String(col + 1);
        cell.appendChild(el('span', 'bd-cal-n', String(d.n)));
        const more = w.more[d.day];
        if (more) {
          cell.appendChild(btn('is-ghost bd-cal-more', `${more} more`, () => { openWeek = w.days[0].day; drawCalendar(host); }, { label: `Show ${more} more on ${PM.dayWords(d.day)}` }));
        }
        if (editor()) {
          takes(cell, (id) => {
            const c = (v.cards || []).find((x) => x.id === id);
            const to = c && PM.moveDates(c, d.day);
            if (to && to.due !== String(c.due || '').slice(0, 10)) change(() => api(`/api/boards/cards/${enc(id)}`, { method: 'PATCH', body: to }), `${c.ref} is due ${PM.dayWords(d.day)}.`);
          });
        }
        week.appendChild(cell);
      });
      for (const b of w.bars) week.appendChild(calBar(b));
      grid.appendChild(week);
    });
    host.appendChild(grid);
  }

  function calBar(b) {
    const x = el('button', `bd-cal-b is-${b.kind} is-${b.state}${b.starts ? ' is-first' : ''}${b.ends ? ' is-last' : ''}${b.late ? ' is-late' : ''}`);
    x.type = 'button';
    x.style.gridColumn = `${b.col} / span ${b.span}`;
    x.style.gridRow = String(b.slot + 2);
    x.appendChild(el('span', 'bd-cal-t', b.title));
    const when = b.from === b.to ? PM.dayWords(b.to) : `${PM.dayWords(b.from)} to ${PM.dayWords(b.to)}`;
    x.title = `${b.ref ? `${b.ref} ` : ''}${b.title}, ${when}${b.late ? ', late' : ''}`;
    if (b.card) {
      x.dataset.priority = b.card.priority || 'none';
      x.addEventListener('click', () => kit.openCard(b.id));
      if (editor()) {
        x.draggable = true;
        x.addEventListener('dragstart', (e) => {
          dragId = b.id;
          // The bars let the days under them take the drop while one is moving.
          setTimeout(() => x.closest('.bd-cal').classList.add('is-moving'), 0);
          try { e.dataTransfer.setData('text/plain', b.id); e.dataTransfer.effectAllowed = 'move'; } catch (_) { /* no data transfer */ }
        });
        x.addEventListener('dragend', () => { dragId = ''; const c = x.closest('.bd-cal'); if (c) c.classList.remove('is-moving'); });
      }
    } else if (editor() && b.stage.state !== 'done') {
      x.addEventListener('click', () => editStage(b.stage));
    } else {
      x.addEventListener('click', () => kit.showPlan());
    }
    return x;
  }

  // ── the drawer: a card's place in the plan, and an epic ────────────────

  /** The plan's fields on a card's drawer: its epic, its sprint or phase, its
   *  size, the day it starts. A Flow board with no epics shows what it did. */
  function cardFields(c, can, patch) {
    const v = view();
    const out = [];
    const word = PM.stageWord(v);
    const es = PM.epics(v);
    const inEpic = c.parent && c.parent.kind === 'epic';
    if (es.length && (!c.parent || inEpic)) {
      const opts = [['', 'None'], ...es.filter((e) => e.epic.state !== 'done' || e.id === c.parent_id).map((e) => [e.id, `${e.ref} ${e.title}`])];
      const s = select(opts, inEpic ? c.parent_id : '');
      s.disabled = !can;
      s.addEventListener('change', () => patch({ parent_id: s.value || null }));
      out.push(field('Epic', s, 'is-wide'));
    }
    if (word) {
      const s = select([['', word === 'sprint' ? 'Backlog' : 'None'], ...PM.stagesOf(v).filter((x) => x.state !== 'done' || x.id === c.stage_id).map((x) => [x.id, x.name])], PM.stageOf(c, v) ? c.stage_id : '');
      s.disabled = !can;
      s.addEventListener('change', async () => { if (!(await patch({ stage_id: s.value || null }))) s.value = c.stage_id || ''; });
      out.push(field(word === 'sprint' ? 'Sprint' : 'Phase', s));
    }
    if (word || (c.points !== null && c.points !== undefined)) {
      const sizes = PM.POINTS.includes(c.points) || c.points === null || c.points === undefined ? PM.POINTS : [...PM.POINTS, c.points].sort((a, b) => a - b);
      const s = select([['', 'Not sized'], ...sizes.map((n) => [String(n), String(n)])], c.points === null || c.points === undefined ? '' : String(c.points));
      s.disabled = !can;
      s.title = PM.TERMS.points;
      s.addEventListener('change', () => patch({ points: s.value === '' ? null : Number(s.value) }));
      out.push(field('Points', s));
    }
    if (word || c.starts || c.due) {
      const s = input('date', c.starts ? String(c.starts).slice(0, 10) : '', { 'aria-label': 'Starts' });
      s.disabled = !can;
      s.addEventListener('change', () => patch({ starts: s.value || null }));
      out.push(field('Starts', s));
    }
    return out;
  }

  /** Three short questions that write an empty story in its usual words. */
  function storyHelp(c, patch) {
    const f = el('form', 'bd-story');
    const h = el('div', 'bd-sec-n');
    h.appendChild(el('span', 'bd-field-l', 'Say it as a story'));
    f.appendChild(h);
    h.appendChild(explain('story', h));
    const who = input('text', '', { maxlength: 120, placeholder: 'a member' });
    const want = input('text', '', { maxlength: 300, placeholder: 'to reset my password' });
    const so = input('text', '', { maxlength: 300, placeholder: 'I can get back in without asking' });
    f.appendChild(field('As', who));
    f.appendChild(field('I want', want));
    f.appendChild(field('So that', so));
    f.appendChild(btn('is-small', 'Write it', null, { type: 'submit' }));
    f.addEventListener('submit', async (e) => {
      e.preventDefault();
      const words = PM.storyWords({ who: who.value, want: want.value, so: so.value });
      if (!words) { want.focus(); return; }
      if (await patch({ body: words })) kit.redrawCard();
    });
    return f;
  }

  /** An epic in the drawer: its progress, the plan waiting for a yes, its
   *  stories, one more, and closing it when they are done. */
  function drawEpic(c, can) {
    const e = c.epic;
    const box = el('section', `bd-goal bd-epic-box is-${e.state}`);
    const h = el('div', 'bd-goal-h');
    h.appendChild(el('h5', 'bd-goal-t', PM.epicWords(e)));
    h.appendChild(explain('epic', h));
    box.appendChild(h);
    if (e.total) {
      box.appendChild(meter(e));
      const got = PM.sum(e);
      if (got.points) box.appendChild(el('p', 'bd-goal-p', got.points));
    }
    const draft = e.state === 'draft';
    if (draft) {
      const p = c.proposal || {};
      box.appendChild(el('p', 'bd-goal-p', p.why || 'Read the stories, leave out what you don\'t want, then use the plan. Nothing starts until you do.'));
    }
    const list = el('div', 'bd-rel');
    const v = view();
    for (const s of c.sub_cards || []) {
      const row = el('div', 'bd-story-row');
      const full = (v && (v.cards || []).find((x) => x.id === s.id)) || s;
      const p = BM.progress(full, v);
      const open = btn('bd-rel-row', '', () => kit.openCard(s.id));
      open.prepend(ring(p, 'bd-prow-ring'));
      open.appendChild(el('span', 'bd-ref', s.ref));
      open.appendChild(el('span', 'bd-rel-t', s.title));
      if (s.points !== null && s.points !== undefined) open.appendChild(points(s));
      open.title = `${s.title}. ${p.words}`;
      row.appendChild(open);
      if (draft && can && s.source === 'epic') {
        row.appendChild(btn('is-icon is-small is-ghost', '', () => change(async () => {
          await api(`/api/boards/cards/${enc(s.id)}`, { method: 'PATCH', body: { archived: true } });
          await kit.openCard(c.id, { quiet: true });
        }, `${s.ref} is left out.`), { icon: 'close', label: `Leave out ${s.title}` }));
      }
      list.appendChild(row);
    }
    if ((c.sub_cards || []).length) box.appendChild(list);
    if (!can) return box;
    if (e.state !== 'done') {
      const f = el('form', 'bd-acc-add');
      const t = input('text', '', { maxlength: 160, placeholder: 'Add a story', 'aria-label': 'Add a story' });
      f.appendChild(t);
      f.appendChild(btn('is-ghost is-small', 'Add', null, { type: 'submit' }));
      f.addEventListener('submit', async (ev) => {
        ev.preventDefault();
        const title = t.value.trim();
        if (!title) { t.focus(); return; }
        t.disabled = true;
        await change(async () => {
          await api(`/api/boards/${enc(c.board_id)}/cards`, { method: 'POST', body: { title, kind: 'story', parent: c.id } });
          await kit.openCard(c.id, { quiet: true });
        });
        t.disabled = false;
      });
      box.appendChild(f);
    }
    const acts = el('div', 'bd-acts');
    const say = (use, words) => async () => {
      const got = await change(() => api(`/api/boards/cards/${enc(c.id)}/plan`, { method: 'POST', body: { use } }), words);
      if (got) await kit.openCard(c.id, { quiet: true });
    };
    if (draft) {
      acts.appendChild(btn('is-primary', 'Use this plan', say(true, 'The plan is in use. Its stories are on the board.'), { icon: 'spark' }));
      acts.appendChild(btn('is-ghost', 'Drop it', say(false, 'Dropped. The epic is still here.')));
    } else if (e.state === 'finished') {
      const shut = (v.columns || []).find((x) => x.kind === 'done');
      acts.appendChild(btn('is-primary', 'Close the epic', async () => {
        await change(() => api(`/api/boards/cards/${enc(c.id)}/move`, { method: 'POST', body: { column: shut ? shut.id : 'done' } }), `${c.title} is closed.`);
        await kit.openCard(c.id, { quiet: true });
      }));
    } else if (e.state === 'empty' || e.state === 'todo' || e.state === 'doing') {
      const b = btn(e.state === 'empty' ? 'is-primary' : 'is-small', e.total ? 'Have Apollo plan more' : 'Plan it with Apollo', async () => {
        b.disabled = true;
        await change(() => planIt(c));
        await kit.openCard(c.id, { quiet: true });
      }, { icon: 'spark' });
      acts.appendChild(b);
      if (!e.total) box.appendChild(el('p', 'bd-hint', 'Apollo reads the board and the project, writes the stories with their size and order, and brings the plan back for your yes.'));
    }
    if (acts.childNodes.length) box.appendChild(acts);
    return box;
  }

  return { dragging: () => !!dragId, wayPicker, drawNow, drawPlan, drawCalendar, cardFields, storyHelp, drawEpic, chip, points, newEpic, explain };
}

export default { createPlan };
