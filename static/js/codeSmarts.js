// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * The language smarts pass (`code-ide` P39): what the project's language
 * server knows, drawn into the editor beyond hover, completion and the
 * underlines (`codeLsp.js`).
 *
 *   * `B2583` inlay hints: the types and parameter names the server infers,
 *     greyed in the line, for the part of the file on screen;
 *   * `B2584` reference counts ("code lens") over each class and function,
 *     a press away from the list of uses;
 *   * `B2585` semantic colouring: a name coloured by what the server says it
 *     is (a type, a function, a parameter), not only by how it is spelled;
 *   * `B2587` the fix lightbulb: when the server has a fix or a refactor for
 *     the cursor's place, a bulb in the gutter offers it;
 *   * `B2588` the refactor preview: each file a rename or a refactor would
 *     change, before and after, read before anything is applied.
 *
 * The outline pane (`B2586`) is the window's own (`codeWindow.js`); its
 * symbol under the cursor comes from `symbolAt` here.
 *
 * Nothing here reads the network: the window hands in a bridge that asks.
 * The pure pieces are exported so node drives them against the real
 * CodeMirror bundle.
 */

import { toOffset } from './codeLsp.js';

/* ───────────── the pure pieces ───────────── */

/** Inlay hints as editor places, in order, each once: `{pos, label, left, right, kind}`. */
export function hintsAt(doc, hints) {
  const out = [];
  const seen = new Set();
  for (const h of hints || []) {
    if (!h || !h.position || !h.label) continue;
    if (h.position.line >= doc.lines) continue;
    const pos = toOffset(doc, h.position);
    const key = `${pos}\u0000${h.label}`;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push({ pos, label: String(h.label).slice(0, 120), left: !!h.pad_left, right: !!h.pad_right,
      kind: h.kind === 2 ? 'param' : 'type' });
  }
  out.sort((a, b) => a.pos - b.pos);
  return out;
}

/**
 * What each semantic token type is drawn as: one of the theme's syntax
 * colours. Keywords, strings, numbers, comments and operators are left to
 * the syntax highlighter, which already reads them right; the server adds
 * what spelling alone cannot tell: which names are types, functions and
 * parameters.
 */
export const TOKEN_TONES = Object.freeze({
  namespace: 'type', type: 'type', class: 'type', enum: 'type', interface: 'type', struct: 'type',
  typeParameter: 'type', function: 'fn', method: 'fn', macro: 'fn', decorator: 'fn',
  parameter: 'param', variable: 'var', enumMember: 'const', event: 'var',
});

/** A token's class names, or '' for one the highlighter is left to. */
export function tokenClass(type, mods) {
  const tone = TOKEN_TONES[type];
  if (!tone) return '';
  const m = new Set(mods || []);
  let cls = `cde-sem cde-sem-${tone}`;
  if (tone === 'var' && m.has('readonly')) cls = 'cde-sem cde-sem-const';
  if (tone === 'fn' && m.has('defaultLibrary')) cls = 'cde-sem cde-sem-lib';
  if (m.has('deprecated')) cls += ' cde-sem-dep';
  return cls;
}

/** The server's `[line, character, length, type, mods]` rows as marks: `{from, to, cls}`, in order, none overlapping. */
export function tokenMarks(doc, tokens) {
  const out = [];
  let last = -1;
  for (const t of tokens || []) {
    if (!Array.isArray(t) || t.length < 4) continue;
    const [line, ch, len, type, mods] = t;
    if (line < 0 || line >= doc.lines || !(len > 0)) continue;
    const cls = tokenClass(type, mods);
    if (!cls) continue;
    const row = doc.line(line + 1);
    const from = row.from + ch;
    const to = Math.min(row.to, from + len);
    if (from < last || from >= to) continue;
    out.push({ from, to, cls });
    last = to;
  }
  out.sort((a, b) => a.from - b.from);
  return out;
}

/** "1 reference", "4 references", "no references". */
export function refsLabel(n) {
  if (!n) return 'no references';
  return `${n} reference${n === 1 ? '' : 's'}`;
}

/** Reference counts grouped by the line they sit over: `{line, from, indent, items: [{name, label, at}]}`. */
export function lensLines(doc, lenses) {
  const by = new Map();
  for (const l of lenses || []) {
    if (!l || !l.position || l.references == null) continue;
    if (l.position.line >= doc.lines) continue;
    const row = doc.line(l.position.line + 1);
    if (!by.has(row.number)) {
      by.set(row.number, { line: row.number, from: row.from,
        indent: (/^[ \t]*/.exec(row.text) || [''])[0].replace(/\t/g, '    ').length, items: [] });
    }
    by.get(row.number).items.push({ name: String(l.name || ''), label: refsLabel(l.references),
      at: toOffset(doc, l.position) });
  }
  return [...by.values()].sort((a, b) => a.line - b.line);
}

/** `text` with LSP edits applied (as the server does), or an Error for edits that overlap. */
export function applyText(text, edits) {
  const starts = [0];
  for (let i = 0; i < text.length; i += 1) if (text.charCodeAt(i) === 10) starts.push(i + 1);
  const at = (p) => {
    const line = Math.max(0, Math.min((p && p.line) || 0, starts.length - 1));
    const end = line + 1 < starts.length ? starts[line + 1] - 1 : text.length;
    return Math.min(end, starts[line] + Math.max(0, (p && p.character) || 0));
  };
  const spans = (edits || []).map((e) => ({ from: at((e.range || {}).start), to: at((e.range || {}).end),
    insert: String(e.newText == null ? '' : e.newText) }));
  spans.sort((a, b) => a.from - b.from || a.to - b.to);
  for (let i = 1; i < spans.length; i += 1) {
    if (spans[i].from < spans[i - 1].to) return new Error('The server’s edits overlap.');
  }
  let out = text;
  for (let i = spans.length - 1; i >= 0; i -= 1) out = out.slice(0, spans[i].from) + spans[i].insert + out.slice(spans[i].to);
  return out;
}

/**
 * The refactor preview's files: each one's text before and after, how many
 * edits it gets, and any that could not be worked out. `texts` maps a path
 * to its text now (the editor's, unsaved, or the file's); a path it lacks
 * is said, not guessed.
 */
export function previewFiles(edit, texts) {
  const out = [];
  for (const [path, edits] of Object.entries((edit && edit.files) || {})) {
    const before = texts[path];
    if (typeof before !== 'string') { out.push({ path, edits: (edits || []).length, error: 'Could not be read.' }); continue; }
    const after = applyText(before, edits);
    if (after instanceof Error) out.push({ path, edits: (edits || []).length, before, error: after.message });
    else out.push({ path, edits: (edits || []).length, before, after });
  }
  out.sort((a, b) => a.path.localeCompare(b.path));
  return out;
}

/** "3 changes in 2 files". */
export function previewSummary(files) {
  const n = files.reduce((s, f) => s + (f.edits || 0), 0);
  const fl = files.length;
  return `${n} change${n === 1 ? '' : 's'} in ${fl} file${fl === 1 ? '' : 's'}`;
}

/** Whether a code action is applied only after the preview: a refactor, or one that reaches past this file. */
export function wantsPreview(action, path) {
  const files = Object.keys((action && action.files) || {});
  if (files.length > 1 || (files.length === 1 && files[0] !== path)) return true;
  return String((action && action.kind) || '').startsWith('refactor');
}

/**
 * The outline row the cursor sits in: the deepest symbol whose whole span
 * holds `line` (0-based), or, for servers that give only where a name is,
 * the last symbol that starts at or before it. -1 for none.
 */
export function symbolAt(symbols, line) {
  let inside = -1;
  let deepest = -1;
  let before = -1;
  (symbols || []).forEach((s, i) => {
    const start = (((s.span || s.range) || {}).start || {}).line;
    if (start == null || start > line) return;
    if (s.span) {
      const end = ((s.span.end || {}).line);
      if (end != null && end >= line && (s.depth || 0) >= deepest) { inside = i; deepest = s.depth || 0; }
    } else {
      before = i;
    }
  });
  return inside !== -1 ? inside : before;
}

/** A Markdown file's headings as outline rows, for a file no server reads. */
export function headingSymbols(text) {
  const out = [];
  let fence = false;
  const lines = String(text || '').split('\n');
  for (let i = 0; i < lines.length; i += 1) {
    if (/^\s*(```|~~~)/.test(lines[i])) fence = !fence;
    if (fence) continue;
    const m = /^(#{1,6})\s+(.+?)\s*#*\s*$/.exec(lines[i]);
    if (m) out.push({ name: m[2], kind: 'heading', depth: m[1].length - 1, range: { start: { line: i, character: 0 } } });
  }
  return out;
}

/* ───────────── the extensions ───────────── */

const _kits = new WeakMap();

/** The effects and fields, made once per CodeMirror bundle. */
export function kit(cm) {
  if (_kits.has(cm)) return _kits.get(cm);
  const { StateField, StateEffect, RangeSet } = cm.state;
  const { Decoration, EditorView, WidgetType, GutterMarker } = cm.view;

  /** Asked again: the settings changed, or the server was (re)started. */
  const refresh = StateEffect.define();
  const setHints = StateEffect.define();
  const setTokens = StateEffect.define();
  const setLens = StateEffect.define();
  const setBulb = StateEffect.define();

  class Hint extends WidgetType {
    constructor(h) { super(); this.h = h; }
    eq(o) { return o.h.label === this.h.label && o.h.left === this.h.left && o.h.right === this.h.right; }
    toDOM() {
      const s = document.createElement('span');
      s.className = `cde-hint cde-hint-${this.h.kind}${this.h.left ? ' is-left' : ''}${this.h.right ? ' is-right' : ''}`;
      s.textContent = this.h.label;
      s.setAttribute('aria-hidden', 'true');
      return s;
    }
    ignoreEvent() { return true; }
  }

  class Lens extends WidgetType {
    constructor(row, open) { super(); this.row = row; this.open = open; }
    eq(o) { return o.row.indent === this.row.indent && o.row.items.map((i) => i.label).join() === this.row.items.map((i) => i.label).join(); }
    toDOM(view) {
      const d = document.createElement('div');
      d.className = 'cde-lens';
      d.style.paddingLeft = `${this.row.indent}ch`;
      this.row.items.forEach((it, i) => {
        if (i) d.appendChild(document.createTextNode(' · '));
        const b = document.createElement('button');
        b.type = 'button';
        b.className = 'cde-lens-btn';
        b.textContent = it.label;
        b.title = `Where ${it.name} is used`;
        b.addEventListener('mousedown', (e) => e.preventDefault());
        b.addEventListener('click', (e) => {
          e.preventDefault();
          // The place moved with the edits since: read it from the widget's line.
          let at = it.at;
          try { const p = view.posAtDOM(d); const ln = view.state.doc.lineAt(p); at = ln.from + (it.at - this.row.from); } catch (_) { /* the drawn place stands */ }
          this.open(view, at);
        });
        d.appendChild(b);
      });
      return d;
    }
    ignoreEvent() { return true; }
    get estimatedHeight() { return 18; }
  }

  class Bulb extends GutterMarker {
    toDOM() {
      const s = document.createElement('span');
      s.className = 'cde-bulb';
      s.title = 'A fix or a refactor for here (Ctrl+.)';
      s.innerHTML = '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true" fill="none" '
        + 'stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">'
        + `<path d="${BULB_PATH}"/></svg>`;
      return s;
    }
  }
  const bulbMarker = new Bulb();

  const mapped = (deco, tr, set) => {
    for (const e of tr.effects) if (e.is(set)) return e.value;
    return tr.docChanged ? deco.map(tr.changes) : deco;
  };
  const hintField = StateField.define({
    create: () => Decoration.none,
    update: (d, tr) => mapped(d, tr, setHints),
    provide: (f) => EditorView.decorations.from(f),
  });
  const tokenField = StateField.define({
    create: () => Decoration.none,
    update: (d, tr) => mapped(d, tr, setTokens),
    // Low precedence: drawn inside the syntax highlighter's spans, so its colour is the one seen.
    provide: (f) => cm.state.Prec.low(EditorView.decorations.from(f)),
  });
  const lensField = StateField.define({
    create: () => Decoration.none,
    update: (d, tr) => mapped(d, tr, setLens),
    provide: (f) => EditorView.decorations.from(f),
  });
  const bulbField = StateField.define({
    create: () => RangeSet.empty,
    update(d, tr) {
      for (const e of tr.effects) if (e.is(setBulb)) return e.value;
      // An edit on its line makes the offer stale; it is asked again at rest.
      return tr.docChanged ? RangeSet.empty : d;
    },
  });

  const k = { refresh, setHints, setTokens, setLens, setBulb, hintField, tokenField, lensField, bulbField,
    Hint, Lens, bulbMarker };
  _kits.set(cm, k);
  return k;
}

const BULB_PATH = 'M9 18.5h6M10 21h4M12 3a6 6 0 00-3.6 10.8c.7.6 1.1 1.4 1.1 2.2v.5h5v-.5c0-.8.4-1.6 1.1-2.2A6 6 0 0012 3z';
export const LIGHTBULB_GLYPH = `<path d="${BULB_PATH}"/>`;

/** How long the editor waits, after the last keystroke or scroll, before asking. */
export const WAITS = Object.freeze({ hints: 450, tokens: 650, lens: 1200, bulb: 400 });

/**
 * The extensions one document gets. `bridge`:
 *   ask(action, body)   -> Promise of the route's answer
 *   on(feature)         -> whether 'inlay_hints', 'code_lens', 'semantic_colours' or 'lightbulb' is on now
 *   references(view, at)  list the uses of the name at `at`
 *   quickFix(view, at)    offer the fixes at `at`
 */
export function smartsExtensions(cm, bridge) {
  const k = kit(cm);
  const { ViewPlugin, Decoration, gutter } = cm.view;
  const { RangeSet } = cm.state;
  const openRefs = (view, at) => bridge.references?.(view, at);

  const driver = ViewPlugin.fromClass(class {
    constructor(view) {
      this.view = view;
      this.timers = {};
      this.seq = { hints: 0, tokens: 0, lens: 0, bulb: 0 };
      this.dead = new Set();            // what this server said it does not offer
      for (const f of ['hints', 'tokens', 'lens']) this.later(f);
    }

    update(u) {
      const again = u.transactions.some((tr) => tr.effects.some((e) => e.is(k.refresh)));
      if (again) this.dead.clear();
      if (u.docChanged || again) { this.later('tokens'); this.later('lens'); }
      if (u.docChanged || u.viewportChanged || again) this.later('hints');
      if (u.selectionSet || u.docChanged || again) this.later('bulb');
    }

    later(what) {
      clearTimeout(this.timers[what]);
      this.timers[what] = setTimeout(() => this.run(what), WAITS[what]);
    }

    destroy() { for (const t of Object.values(this.timers)) clearTimeout(t); }

    /** Clear what is drawn for a feature that is off or not offered. */
    clear(what) {
      const st = this.view.state;
      const field = { hints: k.hintField, tokens: k.tokenField, lens: k.lensField, bulb: k.bulbField }[what];
      const set = { hints: k.setHints, tokens: k.setTokens, lens: k.setLens, bulb: k.setBulb }[what];
      const now = st.field(field, false);
      if (now && now.size) this.view.dispatch({ effects: set.of(what === 'bulb' ? RangeSet.empty : Decoration.none) });
    }

    async run(what) {
      const view = this.view;
      const feature = { hints: 'inlay_hints', tokens: 'semantic_colours', lens: 'code_lens', bulb: 'lightbulb' }[what];
      if (!bridge.on(feature) || this.dead.has(what)) { this.clear(what); return; }
      const doc = view.state.doc;
      const n = ++this.seq[what];
      const text = doc.toString();
      let got;
      try {
        if (what === 'hints') {
          const { from, to } = view.viewport;
          got = await bridge.ask('inlay_hints', { text, range: {
            start: { line: doc.lineAt(from).number - 1, character: 0 },
            end: { line: doc.lineAt(to).number, character: 0 } } });
        } else if (what === 'tokens') {
          got = await bridge.ask('semantic_tokens', { text });
        } else if (what === 'lens') {
          got = await bridge.ask('lens', { text });
        } else {
          const sel = view.state.selection.main;
          if (!view.hasFocus && !sel.empty) { this.clear('bulb'); return; }
          const line = doc.lineAt(sel.head);
          got = await bridge.ask('code_actions', { text, position: { line: line.number - 1, character: sel.head - line.from },
            range: { start: { line: line.number - 1, character: Math.max(0, Math.min(sel.from, sel.to) - line.from) },
              end: { line: line.number - 1, character: Math.max(sel.from, sel.to) <= line.to ? Math.max(sel.from, sel.to) - line.from : line.length } } });
        }
      } catch (e) {
        // 501: the server does not offer it, so it is not asked again until a refresh.
        if (e && (e.status === 501 || /does not offer/.test(String(e.message || '')))) this.dead.add(what);
        return;
      }
      if (n !== this.seq[what] || view.state.doc !== doc || !got) return;
      if (what === 'hints') {
        const deco = Decoration.set(hintsAt(doc, got.hints).map((h) =>
          Decoration.widget({ widget: new k.Hint(h), side: 1 }).range(h.pos)), true);
        view.dispatch({ effects: k.setHints.of(deco) });
      } else if (what === 'tokens') {
        const deco = Decoration.set(tokenMarks(doc, got.tokens).map((m) =>
          Decoration.mark({ class: m.cls }).range(m.from, m.to)), true);
        view.dispatch({ effects: k.setTokens.of(deco) });
      } else if (what === 'lens') {
        const deco = Decoration.set(lensLines(doc, got.lenses).map((row) =>
          Decoration.widget({ widget: new k.Lens(row, openRefs), block: true, side: -1 }).range(row.from)), true);
        view.dispatch({ effects: k.setLens.of(deco) });
      } else {
        const acts = (got.actions || []).filter((a) => Object.keys(a.files || {}).length);
        const line = doc.lineAt(view.state.selection.main.head);
        view.dispatch({ effects: k.setBulb.of(acts.length ? RangeSet.of([k.bulbMarker.range(line.from)]) : RangeSet.empty) });
      }
    }
  });

  const bulbGutter = gutter({
    class: 'cde-bulb-gutter',
    markers: (view) => view.state.field(k.bulbField),
    initialSpacer: () => k.bulbMarker,
    domEventHandlers: {
      mousedown(view, line) {
        let has = false;
        view.state.field(k.bulbField).between(line.from, line.from, () => { has = true; });
        if (!has) return false;
        const head = view.state.selection.main.head;
        const at = head >= line.from && head <= line.to ? head : line.from;
        bridge.quickFix?.(view, at);
        return true;
      },
    },
  });

  return [k.hintField, k.tokenField, k.lensField, k.bulbField, bulbGutter, driver];
}

/** Ask every one of a document's views again (a setting changed). */
export function refreshEffects(cm) {
  return [kit(cm).refresh.of(null)];
}
