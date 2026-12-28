// SPDX-License-Identifier: AGPL-3.0-or-later
//
// `code-ide` P32: the Code page's Design tab, beside the editor, for a page
// (`.html`), a Vue, a Svelte or a JSX file. The page is drawn live in a sandboxed
// frame from the text the editor holds; a palette of elements drags onto it,
// with a guide where the drop will land; picking an element on the canvas
// selects its source, and moving the cursor in the source selects it on the
// canvas; a properties panel edits its text, attributes, classes and common
// CSS, offering the project's own colours and sizes first; the canvas takes a
// phone's, a tablet's or a desktop's width; and the agent can be asked to
// change what is selected (Ctrl+K on its source). In a component file the
// project's own components join the palette, and a drop of one adds its
// import. A picture (a screenshot or a sketch) dropped on the canvas, or
// opened with From a picture, is drafted as markup by the model set in
// Settings → Vision and put in at the selection.
//
// The file is the source of truth (plan § 13): every change here is a change
// to the editor's text, through the editor (`codeDesignModel.js`), so undo,
// live co-editing, checkpoints and review all see it.
//
// The window hands in what it owns: `source()`, the editor view of the file;
// `api(path, opts)`; `ask(view)`, Ctrl+K on the selection; `files()`, the
// project's paths; and `ui`, its own element helpers, so the panel looks like
// the rest of the window.

import * as D from './codeDesignModel.js';
import * as X from './codeXamlModel.js';   // `code-ide` P35: XAML's canvas, palette and properties

const DRAW_AFTER_MS = 200;
const PICTURE_MOST = 8 * 1024 * 1024;   // the server's own limit (`src/code_design.SKETCH_BYTES`)

/**
 * The Design tab's node and its handles: `update()` after the source
 * changed, `follow(state)` after its cursor moved, `dispose()`.
 */
export function designView({ cm, path, project, source, api, ask, files, ui, announce, run }) {
  const { el, ibtn, btn } = ui;
  const kind = D.kindOf(path);
  // `code-ide` P35 (`B2646`): XAML is drawn by Pantheon (WPF can't render on
  // Linux); Avalonia, MAUI and WPF each get the palette and properties they take.
  const xaml = kind === 'xaml';
  const dialectNow = () => { const v = source(); return X.dialect(path, v ? v.state.doc.sliceString(0, Math.min(v.state.doc.length, 4000)) : ''); };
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
  const picture = document.createElement('input');
  picture.type = 'file';
  picture.accept = 'image/png,image/jpeg,image/gif,image/webp';
  picture.hidden = true;
  picture.addEventListener('change', () => { const f = picture.files && picture.files[0]; picture.value = ''; if (f) sketch(f); });
  const fromPicture = btn('From a picture', () => picture.click(), 'cde-design-sketch');
  fromPicture.title = 'Draft a screenshot or a sketch as markup, with the model set in Settings → Vision; or drop the picture on the canvas';
  bar.appendChild(fromPicture);
  bar.appendChild(picture);
  if (xaml) {
    // The model drafts a page's markup, not XAML.
    fromPicture.hidden = true;
    // `B2648`: the real thing, built and run in the workstation's desktop.
    if (typeof run === 'function') {
      const go = btn('Run the app', () => runApp(), 'cde-design-run');
      go.title = 'Build and run the project this file belongs to (dotnet run), in the terminal; the window opens on the workstation desktop';
      bar.appendChild(go);
    }
  }
  const note = el('span', 'cde-design-note');
  note.setAttribute('role', 'status');
  bar.appendChild(note);
  root.appendChild(bar);

  // ── palette, stage, properties ──
  const body = el('div', 'cde-design-body');
  const palette = el('aside', 'cde-design-palette');
  palette.setAttribute('aria-label', 'Elements to add');
  function paletteGroup(group, items, at) {
    const h = el('h3', 'cde-design-h', group);
    const list = el('div', 'cde-design-items');
    for (const it of items) {
      const b = btn(it.label, () => insertAtSelection(it), 'cde-design-item');
      b.title = it.comp ? `${it.comp.path}: drag onto the canvas, or press to add it; its import is added too`
        : 'Drag onto the canvas, or press to add it after the selection';
      b.dataset.item = it.id;
      b.addEventListener('pointerdown', (e) => startDrag(e, { item: it }));
      list.appendChild(b);
    }
    palette.insertBefore(h, at || null);
    palette.insertBefore(list, at || null);
  }
  if (xaml) {
    for (const g of X.palette(dialectNow())) paletteGroup(g.group, g.items);
  } else {
    for (const g of D.PALETTE) {
      paletteGroup(g.group, g.items.map((it) => ({ ...it, html: D.snippetFor(it.html, kind) })));
    }
  }
  // The project's own components, first, for a file that can use them.
  if (kind !== 'html' && !xaml && typeof files === 'function') {
    Promise.resolve().then(() => files()).then((list) => {
      if (!alive) return;
      const found = D.components(list, path, kind);
      if (!found.length) return;
      paletteGroup('This project', found.map((c) => ({ id: `c:${c.name}`, label: c.name, html: `<${c.name} />`, comp: c })),
        palette.firstChild);
    }).catch(() => { /* the plain elements are still there */ });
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

  /** The frame at the chosen width, scaled down when the pane is narrower.
   *  The frame sits out of the stage's flow and the page scrolls inside it,
   *  so its size never feeds back into the stage's (no scrollbars to come and
   *  go, no resize loop). */
  let scale = 1;
  let left = 0;
  function fit() {
    const room = stage.clientWidth || 1;
    const high = stage.clientHeight || 600;
    const px = width.px || room;
    scale = px > room ? room / px : 1;
    left = Math.max(0, Math.floor((room - px * scale) / 2));
    wrap.style.width = `${px}px`;
    wrap.style.height = `${Math.max(200, high / scale)}px`;
    wrap.style.left = `${left}px`;
    wrap.style.transform = scale < 1 ? `scale(${scale})` : '';
    wrap.classList.toggle('is-device', !!width.px);
  }
  const ro = typeof ResizeObserver === 'function' ? new ResizeObserver(() => fit()) : null;
  if (ro) ro.observe(stage);

  // ── drawing ──
  async function page() {
    const st = state();
    if (!st) return null;
    const html = xaml ? X.canvasHtml(cm, st, path) : D.canvasHtml(cm, st, path);
    const n = ++drawing;
    const got = await api('/api/code/design/page', { method: 'POST', body: { project, path, html } });
    if (!alive || n !== drawing) return null;
    if (got && got.page && !xaml) tokens = D.projectTokens({ 'page.css': got.page, 'tailwind.config.js': got.tailwind || '' });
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
      where = Number.isFinite(d.at) ? { at: d.at, place: d.place, tag: d.tag, cell: d.cell || null } : null;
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

  /** Where an addition goes with nothing selected: the page's body, a Vue
   *  file's template, or the file's first element. */
  function home(st) {
    const all = D.elements(cm, st);
    if (xaml) return X.home(all);
    if (kind === 'html') return all.find((x) => x.tag === 'body');
    if (kind === 'vue') return all.find((x) => x.tag === 'template');
    return all.find((x) => !['script', 'style'].includes(x.tag) && !x.selfClosing);
  }

  /** The change a drop of `item` at `target` makes: with its import, for a component. */
  function dropOf(st, item, target, place) {
    const put = D.insert(st, target, place, item.html);
    return item.comp ? D.withImport(cm, st, kind, path, item.comp, put) : put;
  }

  function insertAtSelection(item) {
    const st = state();
    if (!st) return false;
    let target = selected();
    let place = xaml ? (target && X.isPanel(target.tag) && !target.selfClosing ? 'inside' : 'after') : target && !D.isVoid(target.tag) && !target.component && ['body', 'main', 'section', 'div', 'article', 'form', 'ul', 'ol', 'nav', 'header', 'footer', 'aside', 'template'].includes(target.tag) ? 'inside' : 'after';
    if (!target) {
      target = home(st);
      place = 'inside';
    }
    // A XAML file has one root: what is added goes inside it.
    if (xaml && target && place !== 'inside' && !X.parentOf(D.elements(cm, st), target)) place = 'inside';
    if (!target) { say('Pick where it goes on the canvas first.'); return false; }
    return change(dropOf(st, item, target, place), `${item.label} added`);
  }

  // ── a picture drafted as markup ──
  let sketching = false;
  async function sketch(file) {
    if (sketching || xaml) return;
    if (!/^image\/(png|jpeg|gif|webp)$/.test(file.type || '')) { say('That is not a picture the model can read: use a PNG, JPEG, GIF or WebP.'); return; }
    if (file.size > PICTURE_MOST) { say('That picture is over 8 MB.'); return; }
    sketching = true;
    fromPicture.disabled = true;
    say('Drafting the picture as markup…');
    try {
      const image = await new Promise((resolve, reject) => {
        const r = new FileReader();
        r.onload = () => resolve(String(r.result || ''));
        r.onerror = () => reject(r.error || new Error('The picture could not be read.'));
        r.readAsDataURL(file);
      });
      const got = await api('/api/code/design/sketch', { method: 'POST', body: { project, path, image } });
      if (!alive) return;
      const markup = got && typeof got.markup === 'string' ? got.markup.trim() : '';
      if (!markup) { say('The model drew no markup from that picture.'); return; }
      const by = got.model ? ` by ${got.model}` : '';
      if (insertAtSelection({ label: 'The picture', html: D.snippetFor(markup, kind) })) say(`Drafted${by}. Undo takes it out.`);
    } catch (e) {
      if (alive) say(String((e && e.message) || e).slice(0, 160));
    } finally {
      sketching = false;
      fromPicture.disabled = false;
    }
  }
  function pictureIn(e) {
    const items = e.dataTransfer && e.dataTransfer.items;
    return !!items && [...items].some((it) => it.kind === 'file' && /^image\//.test(it.type || ''));
  }
  // A picture dragged in from outside: the shield takes it from the frame.
  root.addEventListener('dragenter', (e) => { if (pictureIn(e)) { shield.hidden = false; stage.classList.add('is-picture'); } });
  shield.addEventListener('dragover', (e) => { if (pictureIn(e)) e.preventDefault(); });
  shield.addEventListener('dragleave', (e) => {
    if (e.target === shield && !drag) { shield.hidden = true; stage.classList.remove('is-picture'); }
  });
  shield.addEventListener('drop', (e) => {
    e.preventDefault();
    shield.hidden = true;
    stage.classList.remove('is-picture');
    const f = e.dataTransfer && [...(e.dataTransfer.files || [])].find((x) => /^image\//.test(x.type || ''));
    if (f) sketch(f);
  });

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
      let at = w.place;
      if (xaml) {
        const all = D.elements(cm, st);
        if (at !== 'inside' && !X.parentOf(all, target)) at = 'inside';
        const cell = at === 'inside' && target.tag === 'grid' ? w.cell : null;
        if (d.what.item) { change(dropOf(st, { ...d.what.item, html: X.inCell(d.what.item.html, cell) }, target, at), `${d.what.item.label} added`); return; }
        // `B2647`: a control dragged to another cell of its own Grid moves by
        // its Grid.Row and Grid.Column, as Visual Studio's designer does.
        const el0 = D.elementFrom(cm, st, d.what.at);
        if (el0 && cell && X.parentOf(all, el0) && X.parentOf(all, el0).from === target.from) {
          setCell(el0, cell);
          return;
        }
      }
      if (d.what.item) change(dropOf(st, d.what.item, target, at), `${d.what.item.label} added`);
      else {
        const el0 = D.elementFrom(cm, st, d.what.at);
        const mv = D.move(cm, st, el0, target, at);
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
    // Enter commits without blurring. Do not commit that same value again
    // on blur: it would put a no-op above the real edit in undo history.
    let committed = input.value;
    const apply = () => {
      const next = input.value;
      if (next === committed) return;
      if (onSet(next) !== false) committed = next;
    };
    input.addEventListener('change', apply);
    input.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !opts.multiline) { e.preventDefault(); apply(); } });
    row.appendChild(input);
    return row;
  }

  function choicesFor(prop) {
    const out = (D.KEYWORDS[prop] || []).map((v) => ({ value: v }));
    if (/color|background/.test(prop)) out.unshift(...tokens.colors.map((c) => ({ value: c.value, label: `${c.name} ${c.shows}` })));
    if (/margin|padding|gap|width|height|radius|font-size/.test(prop)) out.unshift(...tokens.sizes.map((c) => ({ value: c.value, label: `${c.name} ${c.shows}` })));
    return out;
  }

  /** Several attributes of one element set in one change (one undo). */
  function setAttrs(el0, map, label) {
    const st = state();
    if (!st || !el0) return false;
    let cur = st;
    let all = null;
    for (const [name, value] of Object.entries(map)) {
      const e = D.elementFrom(cm, cur, all ? all.mapPos(el0.from) : el0.from);
      const one = e && D.setAttr(e, name, value);
      if (!one) continue;
      const tr = cur.update({ changes: one });
      all = all ? all.compose(tr.changes) : tr.changes;
      cur = tr.state;
    }
    return all ? change({ changes: all, anchor: el0.from }, label) : false;
  }

  function setCell(el0, cell) {
    const r = cell.row | 0;
    const c = cell.col | 0;
    return setAttrs(el0, { 'Grid.Row': r ? String(r) : null, 'Grid.Column': c ? String(c) : null },
      `<${el0.rawTag}> to row ${r}, column ${c}`);
  }

  /** `B2648`: the app this XAML belongs to, built and run in the terminal. */
  function runApp() {
    Promise.resolve().then(() => (typeof files === 'function' ? files() : [])).then((list) => {
      const proj = X.projectFileFor(list, path);
      if (!proj) { say('No .csproj above this file: open the project folder that holds it.'); return; }
      const q = /^[\w./-]+$/.test(proj) ? proj : `'${proj.replace(/'/g, "'\\''")}'`;
      return Promise.resolve(run(`dotnet run --project ${q}`)).then((ok) => {
        say(ok === false ? 'The terminal did not open.' : `Running ${proj}. The window opens on the workstation desktop.`);
      });
    }).catch(() => say('The project\'s files could not be listed.'));
  }

  /** `code-ide` P35 (`B2647`): a XAML control's properties, written as XAML. */
  function paintXamlProps(st, e) {
    const all = D.elements(cm, st);
    const parent = X.parentOf(all, e);
    const dia = dialectNow();
    const head = el('div', 'cde-design-sel');
    head.appendChild(el('code', 'cde-design-tag', `<${e.rawTag}>`));
    if (parent) {
      const mover = btn('Move', () => {}, 'cde-design-move');
      mover.title = 'Drag onto the canvas to move this control; into another cell of its Grid to change its row and column';
      mover.addEventListener('pointerdown', (ev) => startDrag(ev, { at: e.from, tag: e.rawTag }));
      head.appendChild(mover);
    }
    head.appendChild(btn('Ask the agent', () => {
      const v = view();
      if (!v) return;
      v.dispatch({ selection: { anchor: e.from, head: e.to }, scrollIntoView: true });
      ask(v);
    }, 'cde-design-ask'));
    if (parent) head.appendChild(btn('Remove', () => { const s2 = state(); const x = selected(); if (s2 && x) { selectedAt = null; change(D.remove(s2, x), `<${x.rawTag}> removed`); paintProps(); } }, 'cde-design-remove'));
    props.appendChild(head);
    const nameAttr = e.attrs.find((a) => a.name === 'x:Name') ? 'x:Name' : e.attrs.find((a) => a.name === 'Name') ? 'Name' : 'x:Name';
    props.appendChild(field('Name', X.get(e, nameAttr), (v) => change(D.setAttr(selected(), nameAttr, v.trim() || null)), { placeholder: 'used from code' }));
    const words = X.wordsAttr(e);
    const inner = D.textOf(st, e);
    if (inner != null && inner.trim() && !X.get(e, words || 'Content')) {
      props.appendChild(field('Text', inner, (v) => change(D.setText(state(), selected(), v))));
    } else if (words) {
      props.appendChild(field(words, X.get(e, words), (v) => change(D.setAttr(selected(), words, v === '' ? null : v))));
    }
    if (e.tag === 'grid') {
      props.appendChild(el('h3', 'cde-design-h', 'Rows and columns'));
      for (const which of ['Row', 'Column']) {
        const now = X.gridDefs(all, e, which).sizes.join(', ');
        props.appendChild(field(`${which}s`, now, (v) => {
          const s2 = state();
          const g2 = selected();
          const ch = s2 && g2 ? X.setGridDefs(s2, D.elements(cm, s2), g2, which, v, dia) : null;
          if (ch) return change(ch, `${which}s set`);
          say('Sizes are Auto, a number of pixels, or a share like * or 2*, separated by commas.');
          return false;
        }, { placeholder: 'Auto, *, 2*, 100' }));
      }
    }
    const shown = new Set(['x:Name', 'Name', words].filter(Boolean));
    for (const g of X.propertyGroups(e, parent, dia)) {
      props.appendChild(el('h3', 'cde-design-h', g.group));
      for (const p of g.props) {
        shown.add(p.name);
        props.appendChild(field(p.name, X.get(e, p.name) || '', (v) => change(D.setAttr(selected(), p.name, v.trim() === '' ? null : v.trim())),
          { list: (p.list || []).map((x) => ({ value: x })), placeholder: p.hint }));
      }
    }
    const others = e.attrs.filter((a) => !shown.has(a.name) && !/^xmlns(:|$)/.test(a.name) && a.name !== 'x:Class'
      && !/^(Row|Column)Definitions$/.test(a.name));
    if (others.length) {
      props.appendChild(el('h3', 'cde-design-h', 'Other properties'));
      for (const a of others) props.appendChild(field(a.name, X.get(e, a.name), (v) => change(D.setAttr(selected(), a.name, v === '' ? null : v))));
    }
    const add = el('div', 'cde-design-add');
    const name = document.createElement('input');
    name.className = 'cde-design-input';
    name.placeholder = 'property';
    name.setAttribute('aria-label', 'New property name');
    const val = document.createElement('input');
    val.className = 'cde-design-input';
    val.placeholder = 'value';
    val.setAttribute('aria-label', 'New property value');
    add.appendChild(name);
    add.appendChild(val);
    add.appendChild(btn('Add', () => {
      if (!D.attrName(name.value)) { say('That property name cannot be written here.'); return; }
      change(D.setAttr(selected(), name.value, val.value));
    }, 'cde-design-add-btn'));
    props.appendChild(add);
  }

  function paintProps() {
    props.textContent = '';
    const st = state();
    const e = selected();
    if (!st || !e) {
      props.appendChild(el('p', 'cde-design-empty', xaml ? 'Pick a control on the canvas, or put the cursor in one in the code.' : 'Pick an element on the canvas, or put the cursor in one in the code.'));
      return;
    }
    if (xaml) { paintXamlProps(st, e); return; }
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

    const style = D.styleOf(e);
    if (!style) {
      props.appendChild(el('p', 'cde-design-empty', 'Its style is worked out in code; change it there, or ask the agent.'));
      return;
    }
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
