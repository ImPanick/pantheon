// SPDX-License-Identifier: AGPL-3.0-or-later
//
// `code-ide` P36 (`B2649`–`B2651`): the WinForms designer's model. The plan:
// "`Form.Designer.cs`: read `InitializeComponent`, draw the form, drag
// controls, set properties and anchors, write the generated code back in the
// shape Visual Studio writes it, so the file still opens in Visual Studio."
//
// Pure functions over the file's text, no editor needed: `read` finds the
// controls, their properties, which container holds each and where every
// statement is; the writers answer changes (`{from, to, insert}`, in the
// text's own positions, sorted and never overlapping) that the view hands to
// the editor, so undo, live co-editing and review see each one.
//
// Both shapes Visual Studio writes are kept as found: the classic one
// (`this.button1 = new System.Windows.Forms.Button();`) and the one the .NET
// designer writes since 2022 (`button1 = new Button();`). New statements go
// where Visual Studio puts them: a control's creation after the others, its
// block (a `// name` header, then its properties in alphabetical order) before
// the form's own, `Controls.Add` newest first, `BeginInit` and `EndInit` for
// the controls that take them, and its field after the other fields.

/** A designer file: `Form1.Designer.cs`. */
export const DESIGNER = /\.designer\.cs$/i;

const INIT = new Set(['PictureBox', 'NumericUpDown', 'TrackBar', 'DataGridView', 'SplitContainer', 'Chart']);
const CONTAINERS = new Set(['Panel', 'GroupBox', 'FlowLayoutPanel', 'TableLayoutPanel', 'TabPage', 'SplitterPanel', 'UserControl']);

/** Whether a control of `type` holds other controls. */
export function isContainer(type) {
  return CONTAINERS.has(String(type || ''));
}

// ── reading ────────────────────────────────────────────────────────────────

/** Where `{` at `open` closes, past strings, chars and comments; -1 when it doesn't. */
function _close(text, open) {
  let depth = 0;
  for (let i = open; i < text.length; i += 1) {
    const c = text[i];
    if (c === '/' && text[i + 1] === '/') { i = text.indexOf('\n', i); if (i < 0) return -1; continue; }
    if (c === '/' && text[i + 1] === '*') { i = text.indexOf('*/', i + 2); if (i < 0) return -1; i += 1; continue; }
    if (c === '"' || c === "'") { i = _skipString(text, i); continue; }
    if (c === '{') depth += 1;
    else if (c === '}') { depth -= 1; if (depth === 0) return i; }
  }
  return -1;
}

/** The index of a string's or char's closing quote, from its opening one. */
function _skipString(text, i) {
  const q = text[i];
  const verbatim = q === '"' && text[i - 1] === '@';
  for (let j = i + 1; j < text.length; j += 1) {
    if (verbatim) {
      if (text[j] === '"') { if (text[j + 1] === '"') { j += 1; continue; } return j; }
    } else if (text[j] === '\\') j += 1;
    else if (text[j] === q || text[j] === '\n') return j;
  }
  return text.length - 1;
}

/** The statements between `from` and `to`, each `{from, to, text}` (to past its `;`). */
function _statements(text, from, to) {
  const out = [];
  let start = -1;
  let depth = 0;
  for (let i = from; i < to; i += 1) {
    const c = text[i];
    if (c === '/' && text[i + 1] === '/') { const e = text.indexOf('\n', i); i = e < 0 ? to : e; continue; }
    if (c === '/' && text[i + 1] === '*') { const e = text.indexOf('*/', i + 2); i = e < 0 ? to : e + 1; continue; }
    if (/\s/.test(c)) continue;
    if (start < 0) start = i;
    if (c === '"' || c === "'") { i = _skipString(text, i); continue; }
    if (c === '(' || c === '{' || c === '[') depth += 1;
    else if (c === ')' || c === '}' || c === ']') depth -= 1;
    else if (c === ';' && depth <= 0) {
      out.push({ from: start, to: i + 1, text: text.slice(start, i).trim() });
      start = -1;
      depth = 0;
    }
  }
  return out;
}

const RE_NEW = /^(this\.)?(\w+)\s*=\s*new\s+([\w.]+)\s*\(([\s\S]*)\)$/;
const RE_ADD = /^(?:(this\.)?(\w+)\.)?Controls\.Add\(\s*(?:this\.)?(\w+)\s*\)$/;
const RE_SET = /^(this\.)?(\w+)\.(\w+)\s*=\s*([\s\S]+)$/;
const RE_SET_FORM = /^(this\.)?(\w+)\s*=\s*([\s\S]+)$/;
const RE_FIELD = /^[ \t]*(?:private|internal|public|protected)(?:\s+(?:readonly|static))*\s+([\w.<>]+)\s+(\w+)\s*;[ \t]*$/gm;

/**
 * The designer file read: `{ok, why, form, controls, style, ...}`.
 * `controls` is in creation order, each `{name, type, parent, props:
 * {Prop: {expr, from, to, exprFrom}}, created: {from, to}, field: {from, to}}`;
 * `form` holds the form's own properties. `ok` is false, with `why`, for a
 * file that has no `InitializeComponent`.
 */
export function read(text) {
  const src = String(text || '');
  const at = src.search(/void\s+InitializeComponent\s*\(\s*\)/);
  if (at < 0) return { ok: false, why: 'This file has no InitializeComponent method.' };
  const open = src.indexOf('{', at);
  const close = open < 0 ? -1 : _close(src, open);
  if (close < 0) return { ok: false, why: 'InitializeComponent does not close.' };
  const cls = /partial\s+class\s+(\w+)/.exec(src);
  const statements = _statements(src, open + 1, close);
  const controls = [];
  const byName = new Map();
  const form = { name: cls ? cls[1] : 'Form', props: {}, adds: [], stmts: [] };
  const style = { self: false, qualified: false, indent: '            ', fieldIndent: '        ' };
  const others = [];
  // The fields first: a control is a field made with `new` here, which
  // tells `button1 = new Button()` from the form's `ClientSize = new Size(…)`.
  RE_FIELD.lastIndex = 0;
  let f;
  const fields = [];
  while ((f = RE_FIELD.exec(src))) {
    if (f.index > open && f.index < close) continue;
    const from = f.index + (src[f.index] === '\n' ? 1 : 0);
    fields.push({ from, to: f.index + f[0].length, name: f[2], type: f[1] });
  }
  const fieldNames = new Set(fields.map((x) => x.name));
  for (const s of statements) {
    const m = RE_NEW.exec(s.text);
    if (m && fieldNames.has(m[2])) {
      const type = m[3].split('.').pop();
      if (m[1]) style.self = true;
      if (m[3].includes('.')) style.qualified = true;
      const c = { name: m[2], type, fullType: m[3], parent: null, props: {}, created: s, adds: [], stmts: [s] };
      controls.push(c);
      byName.set(c.name, c);
    }
  }
  const lineStart = src.lastIndexOf('\n', statements.length ? statements[0].from : open) + 1;
  if (statements.length) style.indent = /^[ \t]*/.exec(src.slice(lineStart))[0];
  for (const s of statements) {
    if (controls.some((c) => c.created === s)) continue;
    const add = RE_ADD.exec(s.text);
    if (add) {
      const parentName = add[2] && add[2] !== 'this' ? add[2] : null;
      const child = byName.get(add[3]);
      const owner = parentName ? byName.get(parentName) : form;
      if (child) child.parent = parentName;
      if (owner) owner.adds.push({ ...s, child: add[3] });
      if (parentName && byName.get(parentName)) byName.get(parentName).stmts.push(s);
      else form.stmts.push(s);
      continue;
    }
    const set = RE_SET.exec(s.text);
    if (set && byName.has(set[2])) {
      const c = byName.get(set[2]);
      const exprAt = s.from + s.text.length - set[4].length;
      c.props[set[3]] = { expr: set[4].trim(), from: s.from, to: s.to, exprFrom: exprAt, exprTo: s.from + s.text.length };
      c.stmts.push(s);
      continue;
    }
    const fset = RE_SET_FORM.exec(s.text);
    if (fset && !byName.has(fset[2]) && !fieldNames.has(fset[2])) {
      if (fset[1]) style.self = true;
      const exprAt = s.from + s.text.length - fset[3].length;
      form.props[fset[2]] = { expr: fset[3].trim(), from: s.from, to: s.to, exprFrom: exprAt, exprTo: s.from + s.text.length };
      form.stmts.push(s);
      continue;
    }
    // Anything else names the controls it touches (BeginInit, Items.AddRange,
    // events, SuspendLayout): it goes with them when they go.
    for (const c of controls) if (new RegExp(`(^|[^\\w.])(this\\.)?${c.name}\\b`).test(s.text)) c.stmts.push(s);
    others.push(s);
  }
  if (/\bnew\s+System\.Drawing\./.test(src.slice(open, close))) style.qualified = true;
  for (const field of fields) if (byName.has(field.name)) byName.get(field.name).field = field;
  if (fields.length) style.fieldIndent = /^[ \t]*/.exec(src.slice(fields[fields.length - 1].from))[0];
  // Each block's header: `// \n // name\n // ` just above its first property.
  const headers = {};
  for (const m of src.slice(open, close).matchAll(/^[ \t]*\/\/[ \t]*\n[ \t]*\/\/[ \t]*(\w+)[ \t]*\n[ \t]*\/\/[ \t]*\n/gm)) {
    headers[m[1]] = { from: open + m.index, to: open + m.index + m[0].length };
  }
  return { ok: true, text: src, body: { from: open + 1, to: close }, form, controls, byName, style, fields,
    headers, statements, others, autoScale: _sizeF(form.props.AutoScaleDimensions && form.props.AutoScaleDimensions.expr) };
}

// ── values ─────────────────────────────────────────────────────────────────

const _num = (s) => (s == null ? null : Number(String(s).replace(/[FfDdMm]$/, '')));

/** `new Point(12, 34)` / `new System.Drawing.Size(75, 23)` as `[12, 34]`, or null. */
export function pair(expr) {
  const m = /new\s+(?:System\.Drawing\.)?(?:Point|Size)F?\s*\(\s*(-?\d+(?:\.\d+)?[Ff]?)\s*,\s*(-?\d+(?:\.\d+)?[Ff]?)\s*\)/.exec(String(expr || ''));
  return m ? [_num(m[1]), _num(m[2])] : null;
}

function _sizeF(expr) {
  return pair(expr) || [6, 13];
}

/** A C# string literal's text, or null when `expr` is not one. */
export function str(expr) {
  const s = String(expr || '').trim();
  if (/^@"/.test(s)) return s.slice(2, -1).replace(/""/g, '"');
  if (!/^"[\s\S]*"$/.test(s)) return null;
  return s.slice(1, -1).replace(/\\(.)/g, (_, c) => ({ n: '\n', r: '\r', t: '\t', 0: '\0' }[c] ?? c));
}

/** Text as a C# string literal. */
export function lit(text) {
  return `"${String(text).replace(/\\/g, '\\\\').replace(/"/g, '\\"').replace(/\r?\n/g, '\\r\\n').replace(/\t/g, '\\t')}"`;
}

/** The last name of an enum value or a flags expression: `AnchorStyles.Top | AnchorStyles.Right` → ['Top', 'Right']. */
export function flags(expr) {
  return [...String(expr || '').matchAll(/\b(?:AnchorStyles|DockStyle|FlowDirection|BorderStyle|ContentAlignment|FormBorderStyle|AutoScaleMode|FontStyle)\.(\w+)/g)].map((m) => m[1]);
}

/** A colour expression as CSS: `Color.Red`, `SystemColors.Control`, `Color.FromArgb(1, 2, 3)`. */
export function color(expr) {
  const s = String(expr || '');
  const at = s.indexOf('FromArgb(');
  if (at >= 0) {
    // Visual Studio's classic shape casts each: `((int)(((byte)(255))))`.
    const n = s.slice(at + 9).replace(/\((int|byte)\)/g, '').match(/\d+/g) || [];
    if (n.length >= 4) return `rgba(${n[1]},${n[2]},${n[3]},${(+n[0] / 255).toFixed(3)})`;
    if (n.length === 3) return `rgb(${n[0]},${n[1]},${n[2]})`;
  }
  const sys = /SystemColors\.(\w+)/.exec(s);
  if (sys) return { Control: '#f0f0f0', Window: '#ffffff', ControlText: '#000000', WindowText: '#000000', Highlight: '#0078d7', HighlightText: '#ffffff', ControlDark: '#a0a0a0', ControlLight: '#e3e3e3', ButtonFace: '#f0f0f0', InactiveCaption: '#bfcddb', GrayText: '#6d6d6d', Info: '#ffffe1' }[sys[1]] || null;
  const c = /Color\.(\w+)/.exec(s);
  return c ? c[1].toLowerCase() : null;
}

/** A font expression's size in points and whether it is bold. */
export function font(expr) {
  const m = /new\s+(?:System\.Drawing\.)?Font\s*\(\s*("(?:[^"\\]|\\.)*")\s*,\s*(\d+(?:\.\d+)?)[Ff]?/.exec(String(expr || ''));
  if (!m) return null;
  return { family: str(m[1]), size: +m[2], bold: /FontStyle\.Bold/.test(expr), italic: /FontStyle\.Italic/.test(expr) };
}

// ── writing ────────────────────────────────────────────────────────────────

function _P(r) { return r.style.self ? 'this.' : ''; }
function _wf(r, type) { return r.style.qualified ? `System.Windows.Forms.${type}` : type; }
function _dr(r, type) { return r.style.qualified ? `System.Drawing.${type}` : type; }

/** `new Point(x, y)` in the file's own shape. */
export function point(r, x, y) { return `new ${_dr(r, 'Point')}(${Math.round(x)}, ${Math.round(y)})`; }
/** `new Size(w, h)` in the file's own shape. */
export function size(r, w, h) { return `new ${_dr(r, 'Size')}(${Math.max(0, Math.round(w))}, ${Math.max(0, Math.round(h))})`; }

/** Anchors as the file writes them; null for the default (top and left). */
export function anchor(r, sides) {
  const order = ['Top', 'Bottom', 'Left', 'Right'].filter((s) => sides.includes(s));
  if (!order.length) order.push('None');
  if (order.join() === 'Top,Left') return null;
  const one = (s) => `${_wf(r, 'AnchorStyles')}.${s}`;
  if (!r.style.qualified) return order.map(one).join(' | ');
  // Visual Studio's classic shape: every value cast, the whole cast again.
  if (order.length === 1) return `((${_wf(r, 'AnchorStyles')})(${one(order[0])}))`;
  let e = `${one(order[0])} | ${one(order[1])}`;
  for (const s of order.slice(2)) e = `(${e}) \n${r.style.indent}| ${one(s)}`;
  return `((${_wf(r, 'AnchorStyles')})((${e})))`;
}

/** A Dock value as the file writes it; null for None. */
export function dock(r, side) {
  return side && side !== 'None' ? `${_wf(r, 'DockStyle')}.${side}` : null;
}

/** A colour as the file writes it: a named colour, or `Color.FromArgb(r, g, b)` for `#rrggbb`. */
export function colorExpr(r, v) {
  const s = String(v || '').trim();
  if (!s) return null;
  const h = /^#?([0-9a-f]{6})$/i.exec(s);
  if (h) {
    const n = parseInt(h[1], 16);
    return `${_dr(r, 'Color')}.FromArgb(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255})`;
  }
  return /^[A-Za-z]+$/.test(s) ? `${_dr(r, 'Color')}.${s[0].toUpperCase()}${s.slice(1)}` : null;
}

function _lineOf(text, pos) {
  const a = text.lastIndexOf('\n', pos - 1) + 1;
  let b = text.indexOf('\n', pos);
  if (b < 0) b = text.length;
  return { from: a, to: b };
}

/** Whole lines from `from` to `to`, with their line break. */
function _lines(text, from, to) {
  const a = _lineOf(text, from).from;
  const e = _lineOf(text, Math.max(from, to - 1)).to;
  return { from: a, to: Math.min(text.length, e + 1), insert: '' };
}

/** Changes sorted and joined where they touch, as one valid set. */
function _tidy(changes) {
  const list = changes.filter(Boolean).map((c, i) => ({ ...c, i }))
    .sort((a, b) => a.from - b.from || (a.to ?? a.from) - (b.to ?? b.from) || a.i - b.i);
  const out = [];
  for (const c of list) {
    const to = c.to ?? c.from;
    const last = out[out.length - 1];
    // Two insertions at one place become one, in the order they were made.
    if (last && last.from === last.to && c.from === last.from && to === c.from) { last.insert += c.insert || ''; continue; }
    if (last && c.from < last.to) {
      // Overlapping deletions (a statement on a line another took) merge.
      if (!c.insert && !last.insert) { last.to = Math.max(last.to, to); continue; }
      continue;
    }
    out.push({ from: c.from, to, insert: c.insert || '' });
  }
  return out;
}

/** The statement lines of a control's properties, in order. */
function _propOrder(c) {
  return Object.entries(c.props).sort((a, b) => a[1].from - b[1].from);
}

/**
 * The change that sets one property of a control (or of the form, `name`
 * null) to the C# expression `expr`; null takes the statement out. A new
 * statement goes in alphabetical order among the others, as Visual Studio
 * writes them.
 */
export function setProp(r, name, prop, expr) {
  const owner = name ? r.byName.get(name) : r.form;
  if (!owner || !/^\w+$/.test(prop)) return [];
  const now = owner.props[prop];
  if (now) {
    if (expr == null) return [_lines(r.text, now.from, now.to)];
    return _tidy([{ from: now.exprFrom, to: now.exprTo, insert: expr }]);
  }
  if (expr == null) return [];
  const line = `${r.style.indent}${_P(r)}${name ? `${name}.` : ''}${prop} = ${expr};\n`;
  const props = _propOrder(owner);
  const after = props.filter(([k]) => k.toLowerCase() < prop.toLowerCase()).pop();
  const before = props.find(([k]) => k.toLowerCase() > prop.toLowerCase());
  // The form's Controls.Add lines sit where "Controls" falls alphabetically.
  const adds = name ? [] : owner.adds;
  if (!name && adds.length && prop.toLowerCase() > 'controls' && (!after || after[0].toLowerCase() < 'controls')) {
    return _tidy([{ from: _lineOf(r.text, adds[adds.length - 1].to).to + 1, insert: line }]);
  }
  if (before) return _tidy([{ from: _lineOf(r.text, before[1].from).from, insert: line }]);
  if (after) return _tidy([{ from: _lineOf(r.text, after[1].to).to + 1, insert: line }]);
  const last = owner.stmts && owner.stmts.length ? owner.stmts[owner.stmts.length - 1] : (owner.created || null);
  if (last) return _tidy([{ from: _lineOf(r.text, last.to).to + 1, insert: line }]);
  return _tidy([{ from: _lineOf(r.text, r.body.to).from, insert: line }]);
}

/** Several properties of one control in one change set. */
export function setProps(r, name, map) {
  return _tidy(Object.entries(map).flatMap(([p, e]) => setProp(r, name, p, e)));
}

/** Default sizes, at the form's scale (Visual Studio's own for each control). */
const SIZES = {
  Button: [[75, 23], [94, 29]], Label: [[35, 13], [50, 20]], TextBox: [[100, 20], [125, 27]],
  CheckBox: [[80, 17], [101, 24]], RadioButton: [[85, 17], [117, 24]], ComboBox: [[121, 21], [151, 28]],
  ListBox: [[120, 95], [150, 104]], GroupBox: [[200, 100], [250, 125]], Panel: [[200, 100], [250, 125]],
  PictureBox: [[100, 50], [125, 62]], ProgressBar: [[100, 23], [125, 29]], NumericUpDown: [[120, 20], [150, 27]],
  DateTimePicker: [[200, 20], [250, 27]], LinkLabel: [[55, 13], [76, 20]], RichTextBox: [[100, 96], [125, 120]],
};
const TEXTED = new Set(['Button', 'Label', 'CheckBox', 'RadioButton', 'GroupBox', 'LinkLabel']);
const AUTOSIZE = new Set(['Label', 'CheckBox', 'RadioButton', 'LinkLabel']);
const VISUAL = new Set(['Button', 'CheckBox', 'RadioButton']);

/** The palette: the controls a form most often holds. */
export const PALETTE = Object.freeze(Object.keys(SIZES));

/** The next free name for a control of `type`: `button3`. */
export function nameFor(r, type) {
  const base = type[0].toLowerCase() + type.slice(1);
  const taken = new Set([...r.controls.map((c) => c.name), ...r.fields.map((f) => f.name)]);
  for (let n = 1; ; n += 1) if (!taken.has(`${base}${n}`)) return `${base}${n}`;
}

/**
 * The changes that add a control of `type` at `x, y` in `parent` (a
 * container's name, or null for the form), written as Visual Studio writes a
 * new control. `{changes, name}`.
 */
export function addControl(r, type, parent, x, y) {
  if (!SIZES[type] || (parent && !r.byName.has(parent))) return null;
  const name = nameFor(r, type);
  const big = r.autoScale && r.autoScale[1] >= 16;
  const [w, h] = SIZES[type][big ? 1 : 0];
  const P = _P(r);
  const I = r.style.indent;
  const siblings = r.controls.filter((c) => (c.parent || null) === (parent || null)).length;
  const t = r.text;
  const changes = [];
  // 1. created after the others
  const lastNew = r.controls.length ? r.controls[r.controls.length - 1].created : null;
  changes.push({ from: _lineOf(t, lastNew ? lastNew.to : r.body.from).to + 1, insert: `${I}${P}${name} = new ${_wf(r, type)}();\n` });
  // 2. BeginInit / EndInit for the controls that take them
  if (INIT.has(type)) {
    const cast = r.style.self ? `((System.ComponentModel.ISupportInitialize)(this.${name}))` : `((System.ComponentModel.ISupportInitialize)${name})`;
    const suspend = r.others.find((s) => /^(this\.)?SuspendLayout\(\)$/.test(s.text));
    const resume = r.others.find((s) => /^(this\.)?ResumeLayout\(false\)$/.test(s.text));
    if (suspend && resume) {
      const begins = r.others.filter((s) => /\.BeginInit\(\)$/.test(s.text));
      const ends = r.others.filter((s) => /\.EndInit\(\)$/.test(s.text));
      // After the others, or just before the form's own SuspendLayout, as Visual Studio writes it.
      const bAt = begins.length ? _lineOf(t, begins[begins.length - 1].to).to + 1 : _lineOf(t, suspend.from).from;
      changes.push({ from: bAt, insert: `${I}${cast}.BeginInit();\n` });
      const eAt = ends.length ? _lineOf(t, ends[ends.length - 1].to).to + 1 : _lineOf(t, resume.from).from;
      changes.push({ from: eAt, insert: `${I}${cast}.EndInit();\n` });
    }
  }
  // 3. its block, before the form's own
  const props = {
    AutoSize: AUTOSIZE.has(type) ? 'true' : null,
    Location: point(r, x, y),
    Name: lit(name),
    Size: size(r, w, h),
    TabIndex: String(siblings),
    TabStop: type === 'GroupBox' ? 'false' : null,
    Text: TEXTED.has(type) ? lit(name) : null,
    UseVisualStyleBackColor: VISUAL.has(type) ? 'true' : null,
  };
  const block = `${I}// \n${I}// ${name}\n${I}// \n${Object.entries(props).filter(([, v]) => v != null).map(([k, v]) => `${I}${P}${name}.${k} = ${v};\n`).join('')}`;
  const formHead = r.headers[r.form.name];
  const firstForm = Object.values(r.form.props).sort((a, b) => a.from - b.from)[0];
  const blockAt = formHead ? formHead.from : firstForm ? _lineOf(t, firstForm.from).from : _lineOf(t, r.body.to).from;
  changes.push({ from: blockAt, insert: block });
  // 4. Controls.Add, newest first
  const owner = parent ? r.byName.get(parent) : r.form;
  const addLine = `${I}${parent ? `${P}${parent}.` : P}Controls.Add(${P}${name});\n`;
  if (owner.adds.length) changes.push({ from: _lineOf(t, owner.adds[0].from).from, insert: addLine });
  else if (parent) {
    const head = r.headers[parent];
    const first = _propOrder(owner)[0];
    changes.push({ from: head ? head.to : first ? _lineOf(t, first[1].from).from : _lineOf(t, owner.created.to).to + 1, insert: addLine });
  } else {
    const after = _propOrder(r.form).filter(([k]) => k.toLowerCase() < 'controls').pop();
    const before = _propOrder(r.form).find(([k]) => k.toLowerCase() > 'controls');
    changes.push({ from: before ? _lineOf(t, before[1].from).from : after ? _lineOf(t, after[1].to).to + 1 : _lineOf(t, r.body.to).from, insert: addLine });
  }
  // 5. its field, after the others
  const fieldLine = `${r.style.fieldIndent}private ${_wf(r, type)} ${name};\n`;
  const lastField = r.fields.filter((f) => f.from > r.body.to).pop();
  if (lastField) changes.push({ from: _lineOf(t, lastField.to).to + 1, insert: fieldLine });
  else {
    const end = t.indexOf('#endregion', r.body.to);
    const at = end >= 0 ? _lineOf(t, end).to + 1 : _lineOf(t, r.body.to).to + 1;
    changes.push({ from: at, insert: `\n${fieldLine}` });
  }
  return { changes: _tidy(changes), name };
}

/** The controls inside `name`, at any depth. */
function _inside(r, name) {
  const out = [];
  for (const c of r.controls) if (c.parent === name) out.push(c, ..._inside(r, c.name));
  return out;
}

/** The changes that take a control out: its statements, its header, its field
 *  and its Controls.Add, and every control inside it the same way. */
export function removeControl(r, name) {
  const c = r.byName.get(name);
  if (!c) return [];
  const gone = [c, ..._inside(r, name)];
  const names = new Set(gone.map((x) => x.name));
  const changes = [];
  for (const x of gone) {
    for (const s of x.stmts) changes.push(_lines(r.text, s.from, s.to));
    const head = r.headers[x.name];
    if (head) changes.push({ from: head.from, to: head.to, insert: '' });
    if (x.field) changes.push(_lines(r.text, x.field.from, x.field.to));
  }
  const owners = [r.form, ...r.controls];
  for (const o of owners) for (const a of o.adds) if (names.has(a.child)) changes.push(_lines(r.text, a.from, a.to));
  for (const s of r.others) {
    if ([...names].some((n) => new RegExp(`(^|[^\\w.])(this\\.)?${n}\\b`).test(s.text))) changes.push(_lines(r.text, s.from, s.to));
  }
  return _tidy(changes);
}

/** The changes that rename a control in this file: its field, every statement
 *  that names it and its Name. Code in the form's own `.cs` is not touched. */
export function renameControl(r, from, to) {
  if (!/^[A-Za-z_]\w*$/.test(to) || !r.byName.has(from) || r.byName.has(to) || r.fields.some((f) => f.name === to)) return null;
  const changes = [];
  const swap = (a, b) => {
    const text = r.text.slice(a, b);
    let i = 0;
    while (i < text.length) {
      const ch = text[i];
      if (ch === '"' || ch === "'") { i = _skipString(text, i) + 1; continue; }
      if (/[A-Za-z_]/.test(ch) && (i === 0 || !/[\w]/.test(text[i - 1]))) {
        const m = /^\w+/.exec(text.slice(i));
        if (m[0] === from) changes.push({ from: a + i, to: a + i + from.length, insert: to });
        i += m[0].length;
        continue;
      }
      i += 1;
    }
  };
  swap(r.body.from, r.body.to);
  const c = r.byName.get(from);
  if (c.field) swap(c.field.from, c.field.to);
  const n = c.props.Name;
  if (n && str(n.expr) === from) {
    const inExpr = r.text.indexOf(from, n.exprFrom);
    for (let k = 0; k < changes.length; k += 1) if (changes[k].from === inExpr) changes.splice(k, 1);
    changes.push({ from: n.exprFrom, to: n.exprTo, insert: lit(to) });
  }
  const head = r.headers[from];
  if (head) {
    const at = r.text.indexOf(from, head.from);
    if (at >= 0 && at < head.to) changes.push({ from: at, to: at + from.length, insert: to });
  }
  return _tidy(changes);
}

/** The control whose statements hold `pos`, or null for the form. */
export function controlAt(r, pos) {
  for (const c of r.controls) {
    if (c.stmts.some((s) => pos >= _lineOf(r.text, s.from).from && pos <= s.to)) return c;
    if (c.field && pos >= c.field.from && pos <= c.field.to) return c;
    const h = r.headers[c.name];
    if (h && pos >= h.from && pos < h.to) return c;
  }
  return null;
}

/** A control's place and size: `{x, y, w, h, dock, anchor}`, from its properties. */
export function bounds(c) {
  const loc = c.props.Location ? pair(c.props.Location.expr) : null;
  const sz = c.props.Size ? pair(c.props.Size.expr) : (c.props.ClientSize ? pair(c.props.ClientSize.expr) : null);
  const d = c.props.Dock ? flags(c.props.Dock.expr)[0] : 'None';
  const a = c.props.Anchor ? flags(c.props.Anchor.expr) : ['Top', 'Left'];
  return { x: loc ? loc[0] : 0, y: loc ? loc[1] : 0, w: sz ? sz[0] : 75, h: sz ? sz[1] : 23, dock: d || 'None', anchor: a };
}

/** A control's list items, from `Items.AddRange(new object[] {...})`. */
export function items(r, c) {
  const s = c.stmts.find((x) => /\.Items\.AddRange\(/.test(x.text));
  if (!s) return [];
  return [...s.text.matchAll(/"(?:[^"\\]|\\.)*"/g)].map((m) => str(m[0]));
}
