// SPDX-License-Identifier: AGPL-3.0-or-later
//
// `code-ide` P36 (`B2649`–`B2651`): the Design tab for a WinForms
// `Form.Designer.cs`. The form is drawn from `InitializeComponent` beside the
// code: each control at its Location and Size, docked or inside its panel or
// group box. Controls are picked, dragged to move, pulled by their handles to
// resize, nudged with the arrow keys and taken out with Delete; the palette
// drags new controls onto the form or into a container; the properties panel
// sets the name, text, place, size, anchors, dock, colours and the rest. Every
// change is the code Visual Studio would write, through the editor
// (`codeWinFormsModel.js`), so the file still opens in Visual Studio's
// designer, and undo, live co-editing and review see each one.
//
// Drawn here, not run: building and running a WinForms app needs a Windows
// target (plan § 14, P46). The canvas is plain DOM built with textContent, so
// nothing in the file runs.

import * as W from './codeWinFormsModel.js';

const SNAP = 4;
const NAMED = ['Control', 'Window', 'White', 'Black', 'Gray', 'LightGray', 'DarkGray', 'Red', 'Green', 'Blue',
  'Orange', 'SteelBlue', 'Transparent'];

/** The view and its handles: `update()`, `follow(state)`, `dispose()`, `select(name)`. */
export function winformsView({ path, source, ask, ui, announce, run, files }) {
  const { el, btn } = ui;
  const root = el('div', 'cde-design cde-wf');
  root.setAttribute('role', 'region');
  root.setAttribute('aria-label', `Design of ${path}`);
  const bar = el('div', 'cde-design-bar');
  const note = el('span', 'cde-design-note');
  note.setAttribute('role', 'status');
  bar.appendChild(el('span', 'cde-wf-says', 'Drawn by Pantheon; WinForms runs on Windows.'));
  bar.appendChild(note);
  root.appendChild(bar);
  const body = el('div', 'cde-design-body');
  const palette = el('aside', 'cde-design-palette');
  palette.setAttribute('aria-label', 'Controls to add');
  palette.appendChild(el('h3', 'cde-design-h', 'Controls'));
  const list = el('div', 'cde-design-items');
  for (const type of W.PALETTE) {
    const b = btn(type, () => addAt(type, null), 'cde-design-item');
    b.dataset.item = type;
    b.title = 'Drag onto the form or into a panel, or press to add it';
    b.addEventListener('pointerdown', (e) => startAdd(e, type));
    list.appendChild(b);
  }
  palette.appendChild(list);
  const stage = el('div', 'cde-design-stage cde-wf-stage');
  stage.tabIndex = 0;
  stage.setAttribute('aria-label', 'The form. Arrow keys move the selected control; Delete takes it out.');
  const props = el('aside', 'cde-design-props');
  props.setAttribute('aria-label', 'Properties of the selection');
  body.append(palette, stage, props);
  root.appendChild(body);

  let r = null;
  let selected = null;   // a control's name, or '' for the form
  let alive = true;
  const say = (t) => { note.textContent = t || ''; };
  const view = () => source();

  function readNow() {
    const v = view();
    r = v ? W.read(v.state.doc.toString()) : null;
    if (r && r.ok && selected && !r.byName.has(selected)) selected = '';
  }

  /** Changes to the editor, as one step of its history. */
  function change(changes, label) {
    const v = view();
    if (!v || !changes || !changes.length) return false;
    v.dispatch({ changes, userEvent: 'input.design' });
    if (label && announce) announce(label);
    readNow();
    draw();
    paintProps();
    return true;
  }

  // ── drawing ──
  const nodes = new Map();
  let client = null;
  function draw() {
    stage.textContent = '';
    nodes.clear();
    if (!r || !r.ok) {
      stage.appendChild(el('p', 'cde-design-empty', r ? r.why : 'Open the file beside this tab to draw its form.'));
      return;
    }
    const fp = r.form.props;
    const cs = fp.ClientSize ? W.pair(fp.ClientSize.expr) : null;
    const [w, h] = cs || [800, 450];
    const form = el('div', 'cde-wf-form');
    form.dataset.wf = '';
    const title = el('div', 'cde-wf-title', fp.Text ? (W.str(fp.Text.expr) ?? r.form.name) : r.form.name);
    form.appendChild(title);
    client = el('div', 'cde-wf-client');
    client.dataset.wfContainer = '';
    client.style.width = `${w}px`;
    client.style.height = `${h}px`;
    client.style.background = W.color(fp.BackColor && fp.BackColor.expr) || W.color('SystemColors.Control');
    client.style.color = W.color(fp.ForeColor && fp.ForeColor.expr) || W.color('SystemColors.ControlText');
    const ft = W.font(fp.Font && fp.Font.expr);
    if (ft) client.style.fontSize = `${ft.size}pt`;
    form.appendChild(client);
    form.classList.toggle('is-sel', selected === '');
    title.addEventListener('pointerdown', () => pick(''));
    client.addEventListener('pointerdown', (e) => { if (e.target === client) pick(''); });
    stage.appendChild(form);
    const holders = new Map([[null, client]]);
    // A container is drawn before what it holds; the file creates them in any order.
    const ordered = [];
    const placed = new Set();
    const place = (c) => {
      if (placed.has(c.name)) return;
      if (c.parent && r.byName.has(c.parent)) place(r.byName.get(c.parent));
      placed.add(c.name);
      ordered.push(c);
    };
    r.controls.forEach(place);
    for (const c of ordered) {
      const host = holders.get(c.parent && r.byName.has(c.parent) ? c.parent : null) || client;
      if (!_visual(c.type)) continue;
      const node = drawOne(c);
      host.appendChild(node);
      nodes.set(c.name, node);
      if (W.isContainer(c.type) || c.type === 'TabControl') holders.set(c.name, node.querySelector('[data-wf-container]') || node);
    }
    paintSelection();
  }

  function _visual(type) {
    return !/^(Timer|ToolTip|ErrorProvider|ImageList|BindingSource|OpenFileDialog|SaveFileDialog|ColorDialog|FontDialog|FolderBrowserDialog|NotifyIcon|ContextMenuStrip|BackgroundWorker|HelpProvider)$/.test(type);
  }

  function drawOne(c) {
    const b = W.bounds(c);
    const n = el('div', `cde-wf-ctl cde-wf-${c.type.toLowerCase()}`);
    n.dataset.wfName = c.name;
    n.title = `${c.name} (${c.type})`;
    const text = c.props.Text ? W.str(c.props.Text.expr) : null;
    const bg = W.color(c.props.BackColor && c.props.BackColor.expr);
    const fg = W.color(c.props.ForeColor && c.props.ForeColor.expr);
    if (bg) n.style.background = bg;
    if (fg) n.style.color = fg;
    const ft = W.font(c.props.Font && c.props.Font.expr);
    if (ft) { n.style.fontSize = `${ft.size}pt`; if (ft.bold) n.style.fontWeight = '700'; if (ft.italic) n.style.fontStyle = 'italic'; }
    if (c.props.Visible && /false/.test(c.props.Visible.expr)) n.classList.add('is-hidden');
    if (c.props.Enabled && /false/.test(c.props.Enabled.expr)) n.classList.add('is-off');
    const dockSide = b.dock;
    if (dockSide === 'Fill') Object.assign(n.style, { left: '0', top: '0', width: '100%', height: '100%' });
    else if (dockSide === 'Top') Object.assign(n.style, { left: '0', top: '0', width: '100%', height: `${b.h}px` });
    else if (dockSide === 'Bottom') Object.assign(n.style, { left: '0', bottom: '0', width: '100%', height: `${b.h}px` });
    else if (dockSide === 'Left') Object.assign(n.style, { left: '0', top: '0', width: `${b.w}px`, height: '100%' });
    else if (dockSide === 'Right') Object.assign(n.style, { right: '0', top: '0', width: `${b.w}px`, height: '100%' });
    else Object.assign(n.style, { left: `${b.x}px`, top: `${b.y}px`, width: `${b.w}px`, height: `${b.h}px` });
    const label = (t) => el('span', 'cde-wf-text', t == null ? '' : t);
    switch (c.type) {
      case 'Button': n.appendChild(label(text)); break;
      case 'Label': case 'LinkLabel': n.appendChild(label(text)); if (c.props.AutoSize && /true/.test(c.props.AutoSize.expr)) n.classList.add('is-auto'); break;
      case 'TextBox': case 'RichTextBox': case 'MaskedTextBox': n.appendChild(label(text || '')); break;
      case 'CheckBox': case 'RadioButton': {
        const box = el('span', 'cde-wf-box');
        if (c.props.Checked && /true/.test(c.props.Checked.expr)) box.classList.add('is-on');
        n.append(box, label(text));
        break;
      }
      case 'ComboBox': case 'DateTimePicker': case 'NumericUpDown': {
        n.appendChild(label(c.type === 'ComboBox' ? (text ?? W.items(r, c)[0] ?? '') : c.type === 'NumericUpDown' ? (c.props.Value ? c.props.Value.expr.replace(/[^\d.-]/g, '') : '0') : ''));
        n.appendChild(el('span', 'cde-wf-drop'));
        break;
      }
      case 'ListBox': case 'CheckedListBox': for (const it of W.items(r, c)) n.appendChild(el('div', 'cde-wf-item', it)); break;
      case 'GroupBox': {
        n.appendChild(el('span', 'cde-wf-legend', text || ''));
        const inner = el('div', 'cde-wf-inner');
        inner.dataset.wfContainer = c.name;
        n.appendChild(inner);
        break;
      }
      case 'Panel': case 'FlowLayoutPanel': case 'TableLayoutPanel': case 'UserControl': n.dataset.wfContainer = c.name; break;
      case 'ProgressBar': {
        const v = c.props.Value ? Number(c.props.Value.expr) || 0 : 0;
        const fill = el('span', 'cde-wf-fill');
        fill.style.width = `${Math.max(0, Math.min(100, v))}%`;
        n.appendChild(fill);
        break;
      }
      case 'PictureBox': n.appendChild(label('Picture')); break;
      case 'MenuStrip': case 'StatusStrip': case 'ToolStrip': n.appendChild(label(c.type)); break;
      case 'TabControl': {
        const pages = r.controls.filter((p) => p.parent === c.name && p.type === 'TabPage');
        const strip = el('div', 'cde-wf-tabs');
        for (const p of pages) strip.appendChild(el('span', 'cde-wf-tab', p.props.Text ? W.str(p.props.Text.expr) : p.name));
        n.appendChild(strip);
        break;
      }
      case 'DataGridView': n.appendChild(label('Grid of rows')); break;
      default: n.appendChild(label(text || c.type)); n.classList.add('cde-wf-other');
    }
    n.addEventListener('pointerdown', (e) => {
      if (e.button !== 0) return;
      e.stopPropagation();
      pick(c.name);
      startMove(e, c);
    });
    return n;
  }

  // ── selection, and the editor following it ──
  const sel = el('div', 'cde-wf-sel');
  const HANDLES = ['n', 'ne', 'e', 'se', 's', 'sw', 'w', 'nw'];
  for (const hname of HANDLES) {
    const hd = el('span', `cde-wf-h cde-wf-h-${hname}`);
    hd.dataset.h = hname;
    hd.addEventListener('pointerdown', (e) => { e.stopPropagation(); startResize(e, hname); });
    sel.appendChild(hd);
  }
  function paintSelection() {
    sel.remove();
    if (!selected || !nodes.has(selected)) return;
    const n = nodes.get(selected);
    const box = n.getBoundingClientRect();
    const host = stage.getBoundingClientRect();
    Object.assign(sel.style, {
      left: `${box.left - host.left + stage.scrollLeft}px`, top: `${box.top - host.top + stage.scrollTop}px`,
      width: `${box.width}px`, height: `${box.height}px`,
    });
    stage.appendChild(sel);
  }

  function pick(name, fromCode) {
    selected = name;
    for (const [k, n] of nodes) n.classList.toggle('is-sel', k === name);
    const formNode = stage.querySelector('.cde-wf-form');
    if (formNode) formNode.classList.toggle('is-sel', name === '');
    paintSelection();
    paintProps();
    if (fromCode) return;
    const v = view();
    if (!v || !r || !r.ok) return;
    const c = name ? r.byName.get(name) : null;
    const at = c ? c.created.from : (r.headers[r.form.name] ? r.headers[r.form.name].from : r.body.from);
    v.dispatch({ selection: { anchor: at }, scrollIntoView: true, userEvent: 'select.design' });
    stage.focus({ preventScroll: true });
  }

  function follow(st) {
    if (!r || !r.ok) return;
    const c = W.controlAt(r, st.selection.main.head);
    const name = c ? c.name : '';
    if (name !== selected) pick(name, true);
  }

  // ── moving and resizing ──
  let drag = null;
  const snap = (v) => Math.round(v / SNAP) * SNAP;
  function startMove(e, c) {
    const b = W.bounds(c);
    if (b.dock !== 'None') return;
    drag = { kind: 'move', name: c.name, x0: e.clientX, y0: e.clientY, b, live: false };
    window.addEventListener('pointermove', onDrag);
    window.addEventListener('pointerup', endDrag, { once: true });
  }
  function startResize(e, hname) {
    const c = r && r.byName.get(selected);
    if (!c) return;
    drag = { kind: 'size', name: c.name, h: hname, x0: e.clientX, y0: e.clientY, b: W.bounds(c), live: true };
    window.addEventListener('pointermove', onDrag);
    window.addEventListener('pointerup', endDrag, { once: true });
  }
  function boundsOf(d, e) {
    const dx = e.clientX - d.x0;
    const dy = e.clientY - d.y0;
    const b = { ...d.b };
    if (d.kind === 'move') { b.x = snap(d.b.x + dx); b.y = snap(d.b.y + dy); return b; }
    if (d.h.includes('e')) b.w = Math.max(SNAP, snap(d.b.w + dx));
    if (d.h.includes('s')) b.h = Math.max(SNAP, snap(d.b.h + dy));
    if (d.h.includes('w')) { const w = Math.max(SNAP, snap(d.b.w - dx)); b.x = d.b.x + d.b.w - w; b.w = w; }
    if (d.h.includes('n')) { const h = Math.max(SNAP, snap(d.b.h - dy)); b.y = d.b.y + d.b.h - h; b.h = h; }
    return b;
  }
  function onDrag(e) {
    if (!drag) return;
    if (!drag.live && Math.hypot(e.clientX - drag.x0, e.clientY - drag.y0) < 3) return;
    drag.live = true;
    const b = boundsOf(drag, e);
    const n = nodes.get(drag.name);
    if (n) Object.assign(n.style, { left: `${b.x}px`, top: `${b.y}px`, width: `${b.w}px`, height: `${b.h}px` });
    paintSelection();
    say(`${drag.name}: ${b.x}, ${b.y}, ${b.w} × ${b.h}`);
  }
  function endDrag(e) {
    window.removeEventListener('pointermove', onDrag);
    const d = drag;
    drag = null;
    if (!d || !d.live || !r || !r.ok) return;
    const b = boundsOf(d, e);
    const map = {};
    if (b.x !== d.b.x || b.y !== d.b.y) map.Location = W.point(r, b.x, b.y);
    if (b.w !== d.b.w || b.h !== d.b.h) map.Size = W.size(r, b.w, b.h);
    if (Object.keys(map).length) change(W.setProps(r, d.name, map), d.kind === 'move' ? `${d.name} moved` : `${d.name} resized`);
    else draw();
  }

  stage.addEventListener('keydown', (e) => {
    if (!r || !r.ok || !selected) return;
    const c = r.byName.get(selected);
    if (!c) return;
    if (e.key === 'Delete') { e.preventDefault(); remove(); return; }
    const step = e.shiftKey ? 8 : 1;
    const d = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[e.key];
    if (!d) return;
    e.preventDefault();
    const b = W.bounds(c);
    if (b.dock !== 'None') return;
    if (e.ctrlKey) change(W.setProps(r, c.name, { Size: W.size(r, b.w + d[0], b.h + d[1]) }), `${c.name} resized`);
    else change(W.setProps(r, c.name, { Location: W.point(r, b.x + d[0], b.y + d[1]) }), `${c.name} moved`);
  });

  // ── adding from the palette ──
  let adding = null;
  function startAdd(e, type) {
    if (e.button !== 0) return;
    adding = { type, x0: e.clientX, y0: e.clientY, live: false, ghost: null };
    window.addEventListener('pointermove', onAddMove);
    window.addEventListener('pointerup', endAdd, { once: true });
  }
  function onAddMove(e) {
    if (!adding) return;
    if (!adding.live) {
      if (Math.hypot(e.clientX - adding.x0, e.clientY - adding.y0) < 5) return;
      adding.live = true;
      adding.ghost = el('div', 'cde-design-ghost', adding.type);
      document.body.appendChild(adding.ghost);
    }
    adding.ghost.style.left = `${e.clientX + 12}px`;
    adding.ghost.style.top = `${e.clientY + 12}px`;
  }
  function endAdd(e) {
    window.removeEventListener('pointermove', onAddMove);
    const a = adding;
    adding = null;
    if (!a) return;
    if (a.ghost) a.ghost.remove();
    if (!a.live) return;   // a press: the click adds it
    const hit = document.elementsFromPoint(e.clientX, e.clientY).find((x) => x.dataset && 'wfContainer' in x.dataset && stage.contains(x));
    if (!hit) return;
    const box = hit.getBoundingClientRect();
    addAt(a.type, hit.dataset.wfContainer || null, snap(e.clientX - box.left), snap(e.clientY - box.top), true);
  }
  function addAt(type, parent, x, y, dropped) {
    if (!r || !r.ok) { say(r ? r.why : 'The file is not open.'); return; }
    let into = parent;
    let px = x;
    let py = y;
    if (!dropped) {
      // A press adds it into the picked container, or the form, below what is there.
      const c = selected ? r.byName.get(selected) : null;
      into = c && W.isContainer(c.type) ? c.name : c && c.parent ? c.parent : null;
      const kids = r.controls.filter((k) => (k.parent || null) === into).map(W.bounds).filter((b) => b.dock === 'None');
      px = 12;
      py = kids.length ? snap(Math.max(...kids.map((b) => b.y + b.h)) + 8) : 12;
    }
    const got = W.addControl(r, type, into, px, py);
    if (!got) { say(`A ${type} cannot go there.`); return; }
    selected = got.name;
    change(got.changes, `${type} added`);
    pick(got.name);
  }

  function remove() {
    if (!r || !selected) return;
    const name = selected;
    selected = '';
    change(W.removeControl(r, name), `${name} removed`);
  }

  // ── the properties panel ──
  function field(label, value, onSet, opts = {}) {
    const row = el('label', 'cde-design-field');
    row.appendChild(el('span', 'cde-design-label', label));
    const input = document.createElement('input');
    input.className = 'cde-design-input';
    input.value = value == null ? '' : value;
    if (opts.placeholder) input.placeholder = opts.placeholder;
    if (opts.list) {
      const id = `cde-dl-${Math.random().toString(36).slice(2)}`;
      const dl = document.createElement('datalist');
      dl.id = id;
      for (const o of opts.list) { const op = document.createElement('option'); op.value = o; dl.appendChild(op); }
      row.appendChild(dl);
      input.setAttribute('list', id);
    }
    const set = () => { if (input.value !== (value == null ? '' : String(value))) onSet(input.value); };
    input.addEventListener('change', set);
    input.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); set(); } });
    row.appendChild(input);
    return row;
  }
  function check(label, on, onSet) {
    const row = el('label', 'cde-design-field cde-wf-check');
    const box = document.createElement('input');
    box.type = 'checkbox';
    box.checked = !!on;
    box.addEventListener('change', () => onSet(box.checked));
    row.append(box, el('span', 'cde-design-label', label));
    return row;
  }
  const num = (v) => (/^-?\d+$/.test(String(v).trim()) ? Number(v) : null);
  const exprOk = (v) => !/[;\n]/.test(v);

  function paintProps() {
    props.textContent = '';
    if (!r || !r.ok) return;
    const name = selected;
    const c = name ? r.byName.get(name) : null;
    const head = el('div', 'cde-design-sel');
    head.appendChild(el('code', 'cde-design-tag', c ? `${c.type} ${c.name}` : `Form ${r.form.name}`));
    head.appendChild(btn('Ask the agent', () => {
      const v = view();
      if (!v) return;
      const at = c ? c.created : null;
      if (at) v.dispatch({ selection: { anchor: at.from, head: at.to }, scrollIntoView: true });
      ask(v);
    }, 'cde-design-ask'));
    if (c) head.appendChild(btn('Remove', () => remove(), 'cde-design-remove'));
    props.appendChild(head);
    const owner = c || r.form;
    const p = owner.props;
    const shown = new Set(['Name', 'Location', 'Size', 'ClientSize', 'Text', 'Anchor', 'Dock', 'BackColor', 'ForeColor', 'Enabled', 'Visible', 'TabIndex']);
    if (c) {
      props.appendChild(field('Name', c.name, (v) => {
        const ch = W.renameControl(r, c.name, v.trim());
        if (!ch) { say('A name is a C# identifier no other control here has.'); return; }
        selected = v.trim();
        if (change(ch, `Renamed to ${v.trim()}`)) say(`Renamed here. Code in ${path.replace(/\.Designer\.cs$/i, '.cs').split('/').pop()} that names ${c.name} is not changed.`);
      }));
    }
    props.appendChild(field('Text', p.Text ? W.str(p.Text.expr) : '', (v) => change(W.setProp(r, c ? c.name : null, 'Text', W.lit(v)), 'Text set')));
    if (c) {
      const b = W.bounds(c);
      props.appendChild(el('h3', 'cde-design-h', 'Place and size'));
      const at = el('div', 'cde-wf-pair');
      at.append(field('X', b.x, (v) => num(v) != null && change(W.setProp(r, c.name, 'Location', W.point(r, num(v), b.y)))),
        field('Y', b.y, (v) => num(v) != null && change(W.setProp(r, c.name, 'Location', W.point(r, b.x, num(v))))));
      props.appendChild(at);
      const sz = el('div', 'cde-wf-pair');
      sz.append(field('Width', b.w, (v) => num(v) != null && change(W.setProp(r, c.name, 'Size', W.size(r, num(v), b.h)))),
        field('Height', b.h, (v) => num(v) != null && change(W.setProp(r, c.name, 'Size', W.size(r, b.w, num(v))))));
      props.appendChild(sz);
      props.appendChild(el('h3', 'cde-design-h', 'Anchor'));
      const anc = el('div', 'cde-wf-anchor');
      for (const side of ['Top', 'Bottom', 'Left', 'Right']) {
        anc.appendChild(check(side, b.anchor.includes(side), (on) => {
          const now = W.bounds(r.byName.get(c.name)).anchor.filter((s) => s !== side && s !== 'None');
          change(W.setProp(r, c.name, 'Anchor', W.anchor(r, on ? [...now, side] : now)), `Anchor ${on ? 'on' : 'off'} ${side}`);
        }));
      }
      props.appendChild(anc);
      props.appendChild(field('Dock', b.dock, (v) => {
        const s = v.trim();
        if (!/^(None|Top|Bottom|Left|Right|Fill)$/.test(s)) { say('Dock is None, Top, Bottom, Left, Right or Fill.'); return; }
        change(W.setProp(r, c.name, 'Dock', W.dock(r, s)), `Dock ${s}`);
      }, { list: ['None', 'Top', 'Bottom', 'Left', 'Right', 'Fill'] }));
    } else {
      const cs = p.ClientSize ? W.pair(p.ClientSize.expr) : [800, 450];
      props.appendChild(el('h3', 'cde-design-h', 'Size'));
      const sz = el('div', 'cde-wf-pair');
      sz.append(field('Width', cs[0], (v) => num(v) != null && change(W.setProp(r, null, 'ClientSize', W.size(r, num(v), cs[1])))),
        field('Height', cs[1], (v) => num(v) != null && change(W.setProp(r, null, 'ClientSize', W.size(r, cs[0], num(v))))));
      props.appendChild(sz);
    }
    props.appendChild(el('h3', 'cde-design-h', 'Look'));
    for (const prop of ['BackColor', 'ForeColor']) {
      props.appendChild(field(prop, p[prop] ? p[prop].expr : '', (v) => {
        const e = v.trim() ? W.colorExpr(r, v) || (exprOk(v) ? v.trim() : null) : null;
        if (v.trim() && !e) { say('A colour is a name (Red, SteelBlue) or #rrggbb.'); return; }
        change(W.setProp(r, c ? c.name : null, prop, e), `${prop} set`);
      }, { list: NAMED, placeholder: 'Red or #3366cc' }));
    }
    if (c) {
      props.appendChild(el('h3', 'cde-design-h', 'Behaviour'));
      props.appendChild(check('Enabled', !(p.Enabled && /false/.test(p.Enabled.expr)), (on) => change(W.setProp(r, c.name, 'Enabled', on ? null : 'false'))));
      props.appendChild(check('Visible', !(p.Visible && /false/.test(p.Visible.expr)), (on) => change(W.setProp(r, c.name, 'Visible', on ? null : 'false'))));
      props.appendChild(field('TabIndex', p.TabIndex ? p.TabIndex.expr : '', (v) => num(v) != null && change(W.setProp(r, c.name, 'TabIndex', String(num(v))))));
    }
    const others = Object.entries(p).filter(([k]) => !shown.has(k));
    if (others.length) {
      props.appendChild(el('h3', 'cde-design-h', 'Other properties (C#)'));
      for (const [k, v] of others) {
        props.appendChild(field(k, v.expr, (x) => {
          if (!exprOk(x)) { say('One expression, with no semicolon.'); return; }
          change(W.setProp(r, c ? c.name : null, k, x.trim() || null), `${k} set`);
        }));
      }
    }
    const add = el('div', 'cde-design-add');
    const nm = document.createElement('input');
    nm.className = 'cde-design-input';
    nm.placeholder = 'property';
    nm.setAttribute('aria-label', 'New property name');
    const val = document.createElement('input');
    val.className = 'cde-design-input';
    val.placeholder = 'C# value';
    val.setAttribute('aria-label', 'New property value');
    add.append(nm, val, btn('Add', () => {
      if (!/^\w+$/.test(nm.value.trim()) || !val.value.trim() || !exprOk(val.value)) { say('A property name and one C# expression.'); return; }
      change(W.setProp(r, c ? c.name : null, nm.value.trim(), val.value.trim()), `${nm.value.trim()} set`);
    }, 'cde-design-add-btn'));
    props.appendChild(add);
  }

  function update() {
    if (drag || !alive) return;
    readNow();
    draw();
    paintProps();
  }

  function runApp() {
    Promise.resolve().then(() => (typeof files === 'function' ? files() : [])).then((all) => {
      const proj = (all || []).filter((f) => /\.csproj$/i.test(f)).sort((a, b) => b.length - a.length)
        .find((f) => path.startsWith(f.split('/').slice(0, -1).join('/')));
      if (!proj) { say('No .csproj above this file.'); return; }
      return Promise.resolve(run(`dotnet build ${/^[\w./-]+$/.test(proj) ? proj : `'${proj.replace(/'/g, "'\\''")}'`}`))
        .then((ok) => say(ok === false ? 'The terminal did not open.' : `Building ${proj}. Running it needs Windows.`));
    }).catch(() => say('The project\'s files could not be listed.'));
  }
  if (typeof run === 'function') {
    const b = btn('Build', () => runApp(), 'cde-design-run');
    b.title = 'Build the project (dotnet build) in the terminal: the compiler checks the form. Running a WinForms app needs Windows.';
    bar.insertBefore(b, note);
  }

  const ro = typeof ResizeObserver === 'function' ? new ResizeObserver(() => paintSelection()) : null;
  if (ro) ro.observe(stage);
  stage.addEventListener('scroll', () => paintSelection());

  function dispose() {
    alive = false;
    window.removeEventListener('pointermove', onDrag);
    window.removeEventListener('pointermove', onAddMove);
    if (ro) ro.disconnect();
  }

  readNow();
  if (r && r.ok) {
    const v = view();
    const c = v ? W.controlAt(r, v.state.selection.main.head) : null;
    selected = c ? c.name : '';
  }
  draw();
  paintProps();
  return { node: root, update, follow, dispose, select: (name) => pick(name) };
}
