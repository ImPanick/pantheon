// SPDX-License-Identifier: AGPL-3.0-or-later
//
// `code-ide` P32: the Code page's Design tab, beside the editor, for a page
// (`.html`), a Vue or a Svelte file. The page is drawn live in a sandboxed
// frame from the text the editor holds; a palette of elements drags onto it,
// with a guide where the drop will land; picking an element on the canvas
// selects its source, and moving the cursor in the source selects it on the
// canvas; a properties panel edits its text, attributes, classes and common
// CSS, offering the project's own colours and sizes first; the canvas takes a
// phone's, a tablet's or a desktop's width; and the agent can be asked to
// change what is selected (Ctrl+K on its source).
//
// The file is the source of truth (plan § 13): every change here is a change
// to the editor's text, through the editor (`codeDesignModel.js`), so undo,
// live co-editing, checkpoints and review all see it.
//
// The window hands in what it owns: `source()`, the editor view of the file;
// `api(path, opts)`; `ask(view)`, Ctrl+K on the selection; and `ui`, its own
// element helpers, so the panel looks like the rest of the window.

import * as D from './codeDesignModel.js';

const DRAW_AFTER_MS = 200;

/**
 * The Design tab's node and its handles: `update()` after the source
 * changed, `follow(state)` after its cursor moved, `dispose()`.
 */
export function designView({ cm, path, project, source, api, ask, ui, announce }) {
  const { el, ibtn, btn } = ui;
  const root = el('div', 'cde-design');
  root.setAttribute('role', 'region');
  root.setAttribute('aria-label', `Design of ${path}`);

  // ── the bar: pick, widths, draw again ──
  const bar = el('div', 'cde-design-bar');
  const pick = btn('Pick', () => setPicking(!picking), 'cde-design-pick');
  pick.setAttribute('aria-pressed', 'true');
  pick.title = 'Pick an element on the canvas to select its source';
  bar.appendChild(pick);
  const widths = el('div', 'cde-design-widths');
  widths.setAttribute('role', 'group');
  widths.setAttribute('aria-label', 'Canvas width');
  let width = D.WIDTHS[D.WIDTHS.length - 1];
  const widthBtns = D.WIDTHS.map((w) => {
    const b = btn(w.label, () => { width = w; paintWidth(); }, 'cde-design-width');
    b.title = w.px ? `${w.label}: ${w.px} px wide` : 'The width of this pane';
    widths.appendChild(b);
    return [w, b];
  });
  bar.appendChild(widths);
  const again = ibtn('refresh', 'Draw the page again (runs its scripts)', () => load(), 'cde-design-again');
  bar.appendChild(again);
  const note = el('span', 'cde-design-note');
  note.setAttribute('role', 'status');
  bar.appendChild(note);
  root.appendChild(bar);

  // ── palette, stage, properties ──
  const body = el('div', 'cde-design-body');
  const palette = el('aside', 'cde-design-palette');
  palette.setAttribute('aria-label', 'Elements to add');
  for (const g of D.PALETTE) {
    palette.appendChild(el('h3', 'cde-design-h', g.group));
    const list = el('div', 'cde-design-items');
    for (const it of g.items) {
      const b = btn(it.label, () => insertAtSelection(it), 'cde-design-item');
      b.title = `Drag onto the canvas, or press to add it after the selection`;
      b.dataset.item = it.id;
      b.addEventListener('pointerdown', (e) => startDrag(e, { item: it }));
      list.appendChild(b);
    }
    palette.appendChild(list);
  }
  const stage = el('div', 'cde-design-stage');
  const wrap = el('div', 'cde-design-wrap');
  const frame = document.createElement('iframe');
  frame.className = 'cde-design-frame';
  frame.title = `Canvas: ${path}`;
  frame.setAttribute('sandbox', 'allow-scripts');
  wrap.appendChild(frame);
  stage.appendChild(wrap);
  const shield = el('div', 'cde-design-shield');
  shield.hidden = true;
  stage.appendChild(shield);
  const props = el('aside', 'cde-design-props');
  props.setAttribute('aria-label', 'Properties of the selection');
  body.appendChild(palette);
  body.appendChild(stage);
  body.appendChild(props);
  root.appendChild(body);

  let picking = true;
  let selectedAt = null;
  let tokens = { colors: [], sizes: [] };
  let drawTimer = 0;
  let drawing = 0;
  let ready = false;
  let alive = true;

  const view = () => source();
  const state = () => { const v = view(); return v ? v.state : null; };
  const say = (text) => { note.textContent = text || ''; };

  function setPicking(on) {
    picking = on;
    pick.setAttribute('aria-pressed', on ? 'true' : 'false');
    send({ type: 'pick-mode', on });
  }

  function send(msg) {
    if (frame.contentWindow) frame.contentWindow.postMessage(msg, '*');
  }

  function paintWidth() {
    for (const [w, b] of widthBtns) b.setAttribute('aria-pressed', w === width ? 'true' : 'false');
    fit();
  }

  /** The frame at the chosen width, scaled down when the pane is narrower. */
  let scale = 1;
  function fit() {
    const room = stage.clientWidth || 1;
    const px = width.px || room;
    scale = px > room ? room / px : 1;
    wrap.style.width = `${px}px`;
    wrap.style.height = `${Math.max(200, (stage.clientHeight || 600) / scale)}px`;
    wrap.style.transform = scale < 1 ? `scale(${scale})` : '';
    wrap.classList.toggle('is-device', !!width.px);
  }
  const ro = typeof ResizeObserver === 'function' ? new ResizeObserver(() => fit()) : null;
  if (ro) ro.observe(stage);

  // ── drawing ──
  async function page() {
    const st = state();
    if (!st) return null;
    const html = D.canvasHtml(cm, st, path);
    const n = ++drawing;
    const got = await api('/api/code/design/page', { method: 'POST', body: { project, path, html } });
    if (!alive || n !== drawing) return null;
    if (got && got.page) tokens = D.projectTokens({ 'page.css': got.page });
    if (got && got.missing && got.missing.length) say(`Not in the project: ${got.missing.slice(0, 3).join(', ')}`);
    else say('');
    return got;
  }

  async function load() {
    ready = false;
    try {
      const got = await page();
      if (got && got.token) frame.src = `/api/code/design/page/${encodeURIComponent(got.token)}`;
    } catch (e) {
      say(`The page could not be drawn: ${String((e && e.message) || e).slice(0, 120)}`);
    }
  }

  function update() {
    clearTimeout(drawTimer);
    drawTimer = setTimeout(async () => {
      if (!ready) return load();
      try {
        const got = await page();
        if (got && typeof got.page === 'string') send({ type: 'draw', html: got.page });
      } catch (_) { /* the next change draws again */ }
      paintProps();
    }, DRAW_AFTER_MS);
  }

  // ── the frame's messages ──
  let whereId = 0;
  let where = null;
  function onMessage(ev) {
    if (ev.source !== frame.contentWindow) return;
    const d = ev.data || {};
    if (!d.pantheonDesign) return;
    if (d.type === 'ready') {
      ready = true;
      send({ type: 'pick-mode', on: picking });
      if (selectedAt != null) send({ type: 'show', at: selectedAt });
    } else if (d.type === 'drawn') {
      if (selectedAt != null) send({ type: 'show', at: selectedAt });
    } else if (d.type === 'pick' && Number.isFinite(d.at)) {
      selectSource(d.at);
    } else if (d.type === 'where' && d.id === whereId) {
      where = Number.isFinite(d.at) ? { at: d.at, place: d.place, tag: d.tag } : null;
    }
  }
  window.addEventListener('message', onMessage);

  /** Select the element starting at `at` in the editor, and show it. */
  function selectSource(at) {
    const v = view();
    if (!v) return;
    const e = D.elementFrom(cm, v.state, at);
    if (!e) return;
    selectedAt = e.from;
    v.dispatch({ selection: { anchor: e.from, head: e.openTo }, scrollIntoView: true, userEvent: 'select.design' });
    send({ type: 'show', at: e.from });
    paintProps();
  }

  /** The editor's cursor moved: select what it is in on the canvas. */
  function follow(st) {
    const e = D.elementAt(cm, st, Math.min(st.doc.length, st.selection.main.from + 1));
    const at = e ? e.from : null;
    if (at === selectedAt) return;
    selectedAt = at;
    send({ type: 'show', at, scroll: true });
    paintProps();
  }

  // ── changes, always through the editor ──
  function change(spec, label) {
    const v = view();
    if (!v || !spec) return false;
    const changes = spec.changes !== undefined ? spec.changes : spec;
    v.dispatch({ changes, userEvent: 'input.design' });
    if (spec.anchor != null) {
      const e = D.elementFrom(cm, v.state, spec.anchor);
      if (e) {
        selectedAt = e.from;
        v.dispatch({ selection: { anchor: e.from, head: e.openTo }, scrollIntoView: true, userEvent: 'select.design' });
      }
    }
    if (label && announce) announce(label);
    update();
    return true;
  }

  function selected() {
    const st = state();
    return st && selectedAt != null ? D.elementFrom(cm, st, selectedAt) : null;
  }

  function insertAtSelection(item) {
    const st = state();
    if (!st) return;
    let target = selected();
    let place = target && !D.isVoid(target.tag) && ['body', 'main', 'section', 'div', 'article', 'form', 'ul', 'ol', 'nav', 'header', 'footer', 'aside'].includes(target.tag) ? 'inside' : 'after';
    if (!target) {
      target = D.elements(cm, st).find((x) => x.tag === 'body') || D.elements(cm, st).find((x) => x.tag === 'template');
      place = 'inside';
    }
    if (!target) { say('Pick where it goes on the canvas first.'); return; }
    change(D.insert(st, target, place, item.html), `${item.label} added`);
  }

  // ── dragging from the palette, or the selection, onto the canvas ──
  let drag = null;
  function startDrag(e, what) {
    if (e.button !== 0) return;
    drag = { what, x0: e.clientX, y0: e.clientY, live: false, ghost: null };
    window.addEventListener('pointermove', onDragMove);
    window.addEventListener('pointerup', onDragEnd, { once: true });
  }
  function onDragMove(e) {
    if (!drag) return;
    if (!drag.live) {
      if (Math.hypot(e.clientX - drag.x0, e.clientY - drag.y0) < 5) return;
      drag.live = true;
      drag.ghost = el('div', 'cde-design-ghost', drag.what.item ? drag.what.item.label : `Move <${drag.what.tag}>`);
      document.body.appendChild(drag.ghost);
      shield.hidden = false;
    }
    drag.ghost.style.left = `${e.clientX + 12}px`;
    drag.ghost.style.top = `${e.clientY + 12}px`;
    const r = wrap.getBoundingClientRect();
    if (e.clientX < r.left || e.clientY < r.top || e.clientX > r.right || e.clientY > r.bottom) {
      where = null;
      send({ type: 'where-off' });
      return;
    }
    whereId += 1;
    send({ type: 'where', id: whereId, x: (e.clientX - r.left) / scale, y: (e.clientY - r.top) / scale });
  }
  function onDragEnd() {
    window.removeEventListener('pointermove', onDragMove);
    const d = drag;
    drag = null;
    shield.hidden = true;
    send({ type: 'where-off' });
    if (!d || !d.live) return;
    if (d.ghost) d.ghost.remove();
    // The frame answers where asynchronously; the last answer is the drop.
    setTimeout(() => {
      const w = where;
      where = null;
      const st = state();
      if (!w || !st) return;
      const target = D.elementFrom(cm, st, w.at);
      if (!target) return;
      if (d.what.item) change(D.insert(st, target, w.place, d.what.item.html), `${d.what.item.label} added`);
      else {
        const el0 = D.elementFrom(cm, st, d.what.at);
        const mv = D.move(cm, st, el0, target, w.place);
        if (mv) change(mv, `<${el0.tag}> moved`);
        else say('An element cannot go inside itself.');
      }
    }, 40);
  }

  // ── the properties panel ──
  function field(label, value, onSet, opts = {}) {
    const row = el('label', 'cde-design-field');
    row.appendChild(el('span', 'cde-design-label', label));
    const input = opts.multiline ? document.createElement('textarea') : document.createElement('input');
    input.className = 'cde-design-input';
    input.value = value == null ? '' : value;
    if (opts.placeholder) input.placeholder = opts.placeholder;
    if (opts.list) {
      const id = `cde-dl-${Math.random().toString(36).slice(2)}`;
      const dl = document.createElement('datalist');
      dl.id = id;
      for (const o of opts.list) {
        const op = document.createElement('option');
        op.value = o.value;
        if (o.label) op.label = o.label;
        dl.appendChild(op);
      }
      row.appendChild(dl);
      input.setAttribute('list', id);
    }
    input.addEventListener('change', () => onSet(input.value));
    input.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !opts.multiline) { e.preventDefault(); onSet(input.value); } });
    row.appendChild(input);
    return row;
  }

  function choicesFor(prop) {
    const out = (D.KEYWORDS[prop] || []).map((v) => ({ value: v }));
    if (/color|background/.test(prop)) out.unshift(...tokens.colors.map((c) => ({ value: c.value, label: `${c.name} ${c.shows}` })));
    if (/margin|padding|gap|width|height|radius|font-size/.test(prop)) out.unshift(...tokens.sizes.map((c) => ({ value: c.value, label: `${c.name} ${c.shows}` })));
    return out;
  }

  function paintProps() {
    props.textContent = '';
    const st = state();
    const e = selected();
    if (!st || !e) {
      props.appendChild(el('p', 'cde-design-empty', 'Pick an element on the canvas, or put the cursor in one in the code.'));
      return;
    }
    const head = el('div', 'cde-design-sel');
    head.appendChild(el('code', 'cde-design-tag', `<${e.rawTag}>`));
    const mover = btn('Move', () => {}, 'cde-design-move');
    mover.title = 'Drag onto the canvas to move this element';
    mover.addEventListener('pointerdown', (ev) => startDrag(ev, { at: e.from, tag: e.tag }));
    head.appendChild(mover);
    head.appendChild(btn('Ask the agent', () => {
      const v = view();
      if (!v) return;
      v.dispatch({ selection: { anchor: e.from, head: e.to }, scrollIntoView: true });
      ask(v);
    }, 'cde-design-ask'));
    head.appendChild(btn('Remove', () => { const s2 = state(); const x = selected(); if (s2 && x) { selectedAt = null; change(D.remove(s2, x), `<${x.tag}> removed`); paintProps(); } }, 'cde-design-remove'));
    props.appendChild(head);

    const text = D.textOf(st, e);
    if (text != null) props.appendChild(field('Text', text, (v) => change(D.setText(state(), selected(), v)), { multiline: text.length > 40 }));
    props.appendChild(field('Id', D.attr(e, 'id'), (v) => change(D.setAttr(selected(), 'id', v || null))));
    props.appendChild(field('Classes', D.attr(e, 'class'), (v) => change(D.setAttr(selected(), 'class', v.trim() || null)), { placeholder: 'card wide' }));

    const others = e.attrs.filter((a) => !['id', 'class', 'style'].includes(a.name.toLowerCase()));
    if (others.length) {
      props.appendChild(el('h3', 'cde-design-h', 'Attributes'));
      for (const a of others) {
        props.appendChild(field(a.name, a.value, (v) => change(D.setAttr(selected(), a.name, v === '' && !['alt', 'value'].includes(a.name) ? null : v))));
      }
    }
    const add = el('div', 'cde-design-add');
    const name = document.createElement('input');
    name.className = 'cde-design-input';
    name.placeholder = 'attribute';
    name.setAttribute('aria-label', 'New attribute name');
    const val = document.createElement('input');
    val.className = 'cde-design-input';
    val.placeholder = 'value';
    val.setAttribute('aria-label', 'New attribute value');
    add.appendChild(name);
    add.appendChild(val);
    add.appendChild(btn('Add', () => {
      if (!D.attrName(name.value)) { say('That attribute name cannot be written here.'); return; }
      change(D.setAttr(selected(), name.value, val.value));
    }, 'cde-design-add-btn'));
    props.appendChild(add);

    const style = D.parseStyle(D.attr(e, 'style'));
    for (const g of D.STYLE_GROUPS) {
      props.appendChild(el('h3', 'cde-design-h', g.group));
      for (const p of g.props) {
        props.appendChild(field(p, style[p] || '', (v) => change(D.setStyle(selected(), p, v.trim())), { list: choicesFor(p) }));
      }
    }
  }

  function dispose() {
    alive = false;
    clearTimeout(drawTimer);
    window.removeEventListener('message', onMessage);
    window.removeEventListener('pointermove', onDragMove);
    if (ro) ro.disconnect();
    if (drag && drag.ghost) drag.ghost.remove();
  }

  paintWidth();
  paintProps();
  const st0 = state();
  if (st0) {
    const e = D.elementAt(cm, st0, Math.min(st0.doc.length, st0.selection.main.from + 1));
    selectedAt = e ? e.from : null;
    paintProps();
  }
  load();
  return { node: root, update, follow, dispose, select: selectSource };
}
