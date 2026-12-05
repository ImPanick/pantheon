// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * The editor's side of the project's language servers (`code-ide` P6, `B2325`).
 *
 * Pantheon runs one language server per project and language in the person's
 * workstation (`src/code_lsp.py`) and is its only client, so the editor and
 * the agent see the same diagnostics from the same process. This module turns
 * what the `/api/code/lsp` routes answer into CodeMirror: underlined problems
 * and their gutter, completion, hover, signature help, and the keys that go
 * to a definition (F12), list references (Shift+F12), rename (F2) and format
 * (Shift+Alt+F). The window (`codeWindow.js`) supplies the bridge: how to ask,
 * where to go, how to list, how to say something.
 *
 * Positions: LSP counts UTF-16 code units, and so does a CodeMirror document,
 * so a character offset on a line is the same number on both sides.
 */

/** `{line, character}` (0-based) for a document offset. */
export function toPosition(doc, pos) {
  const line = doc.lineAt(Math.max(0, Math.min(pos, doc.length)));
  return { line: line.number - 1, character: pos - line.from };
}

/** The document offset of an LSP position, held inside the document. */
export function toOffset(doc, p) {
  const n = Math.max(1, Math.min((p && p.line != null ? p.line : 0) + 1, doc.lines));
  const line = doc.line(n);
  return Math.min(line.to, line.from + Math.max(0, (p && p.character) || 0));
}

/** The server's diagnostics as CodeMirror's lint diagnostics. */
export function diagnosticsFor(doc, items) {
  const out = [];
  for (const d of items || []) {
    const r = d.range || {};
    let from = toOffset(doc, r.start);
    let to = toOffset(doc, r.end || r.start);
    if (to < from) [from, to] = [to, from];
    const severity = d.severity === 'error' || d.severity === 'warning' ? d.severity
      : d.severity === 'hint' ? 'hint' : 'info';
    const src = d.source ? `${d.source}${d.code ? ` ${d.code}` : ''}` : '';
    out.push({ from, to, severity, message: String(d.message || ''), source: src || undefined });
  }
  return out;
}

/** A server's text edits as one CodeMirror change set's specs, in order. */
export function changesFor(doc, edits) {
  const out = (edits || []).map((e) => ({
    from: toOffset(doc, (e.range || {}).start), to: toOffset(doc, (e.range || {}).end),
    insert: String(e.newText == null ? '' : e.newText),
  }));
  out.sort((a, b) => a.from - b.from || a.to - b.to);
  for (let i = 1; i < out.length; i += 1) {
    if (out[i].from < out[i - 1].to) throw new Error('The server’s edits overlap.');
  }
  return out;
}

const KIND_TYPE = {
  method: 'method', function: 'function', constructor: 'class', field: 'property', variable: 'variable',
  class: 'class', interface: 'interface', module: 'namespace', property: 'property', enum: 'enum',
  keyword: 'keyword', snippet: 'text', constant: 'constant', struct: 'class', type: 'type',
  'enum member': 'enum', value: 'constant', text: 'text', file: 'text', folder: 'text',
};

/** Completion items as CodeMirror options, with where they start. */
export function optionsFor(doc, items, fallbackFrom) {
  let from = fallbackFrom;
  const options = [];
  for (const it of items || []) {
    const opt = { label: it.label, type: KIND_TYPE[it.kind] || 'text', detail: it.detail || undefined,
      boost: it.preselect ? 50 : 0 };
    if (it.documentation) opt.info = it.documentation;
    if (it.sort) opt.sortText = it.sort;
    if (it.edit && it.edit.range) {
      const a = toOffset(doc, it.edit.range.start);
      const b = toOffset(doc, it.edit.range.end);
      from = Math.min(from, a);
      const text = String(it.edit.newText || '');
      opt.apply = (view, _c, f, t) => view.dispatch({ changes: { from: a, to: Math.max(b, t), insert: text },
        selection: { anchor: a + text.length } });
    } else if (it.insert && it.insert !== it.label) {
      opt.apply = it.insert;
    }
    options.push(opt);
  }
  // A server's own order (sortText) wins over CodeMirror's fuzzy score ties.
  options.sort((x, y) => String(x.sortText || x.label).localeCompare(String(y.sortText || y.label)));
  return { from, options };
}

/** Markdown as blocks of code and prose, to draw with textContent only. */
export function markdownBlocks(md) {
  const out = [];
  const re = /```([\w+-]*)\n?([\s\S]*?)```/g;
  let last = 0;
  let m;
  const text = String(md || '');
  while ((m = re.exec(text))) {
    const before = text.slice(last, m.index).trim();
    if (before) out.push({ code: false, text: before });
    out.push({ code: true, lang: m[1] || '', text: m[2].replace(/\n$/, '') });
    last = re.lastIndex;
  }
  const rest = text.slice(last).trim();
  if (rest) out.push({ code: false, text: rest.replace(/\\([\\`*_{}[\]()#+\-.!])/g, '$1') });
  return out;
}

function _drawMarkdown(md, cls) {
  const box = document.createElement('div');
  box.className = cls;
  for (const b of markdownBlocks(md)) {
    const el = document.createElement(b.code ? 'pre' : 'p');
    el.textContent = b.text;
    box.appendChild(el);
  }
  return box;
}

/** A signature's label with its active parameter marked: `[before, param, after]`. */
export function signatureParts(sig, index) {
  const label = String(sig.label || '');
  const p = (sig.parameters || [])[index == null ? -1 : index];
  if (!p) return [label, '', ''];
  const at = label.indexOf(p);
  if (at < 0) return [label, '', ''];
  return [label.slice(0, at), p, label.slice(at + p.length)];
}

/**
 * The extensions one document gets. `bridge`:
 *   ask(action, body) -> Promise of the route's answer
 *   sync(text)        -> Promise of {server, diagnostics}
 *   onDiagnostics(list)  told every new set (for the tab's count)
 */
export function lspExtensions(cm, bridge) {
  const { EditorView, keymap, hoverTooltip, showTooltip } = cm.view;
  const { StateField, StateEffect, EditorState } = cm.state;

  const lint = cm.lint.linter(async (view) => {
    const doc = view.state.doc;
    let got;
    try { got = await bridge.sync(doc.toString()); } catch (_) { return []; }
    if (view.state.doc !== doc) return [];          // typed meanwhile: the next pass draws it
    const list = diagnosticsFor(doc, got && got.diagnostics);
    bridge.onDiagnostics?.(list);
    return list;
  }, { delay: 350 });

  const complete = async (context) => {
    const word = context.matchBefore(/[\w$]*/);
    const before = context.state.sliceDoc(Math.max(0, context.pos - 1), context.pos);
    if (!context.explicit && (!word || word.from === word.to) && before !== '.') return null;
    let got;
    try {
      got = await bridge.ask('completion', { text: context.state.doc.toString(),
        position: toPosition(context.state.doc, context.pos) });
    } catch (_) { return null; }
    if (context.aborted || !got || !(got.items || []).length) return null;
    const { from, options } = optionsFor(context.state.doc, got.items, word ? word.from : context.pos);
    return { from, options, validFor: got.incomplete ? undefined : /^[\w$]*$/ };
  };

  const hover = hoverTooltip(async (view, pos) => {
    let got;
    try {
      got = await bridge.ask('hover', { text: view.state.doc.toString(), position: toPosition(view.state.doc, pos) });
    } catch (_) { return null; }
    if (!got || !got.markdown) return null;
    const range = got.range;
    return {
      pos: range ? toOffset(view.state.doc, range.start) : pos,
      end: range ? toOffset(view.state.doc, range.end) : pos,
      above: true,
      create: () => ({ dom: _drawMarkdown(got.markdown, 'cde-lsp-hover') }),
    };
  }, { hoverTime: 450 });

  // Signature help: a tooltip at the call's bracket, while typing its arguments.
  const setSig = StateEffect.define();
  const sigField = StateField.define({
    create: () => null,
    update(value, tr) {
      for (const e of tr.effects) if (e.is(setSig)) return e.value;
      if (value && tr.docChanged) return { ...value, pos: tr.changes.mapPos(value.pos) };
      return value;
    },
    provide: (f) => showTooltip.from(f, (v) => (v ? {
      pos: v.pos, above: true, strictSide: false,
      create: () => {
        const dom = document.createElement('div');
        dom.className = 'cde-lsp-sig';
        const sig = v.items[v.active] || v.items[0];
        const [a, p, b] = signatureParts(sig, sig.active_parameter != null ? sig.active_parameter : v.parameter);
        const line = document.createElement('code');
        line.append(a);
        if (p) { const mark = document.createElement('strong'); mark.textContent = p; line.append(mark); }
        line.append(b);
        dom.appendChild(line);
        if (sig.documentation) dom.appendChild(_drawMarkdown(sig.documentation, 'cde-lsp-sig-doc'));
        return { dom };
      },
    } : null)),
  });
  const askSignature = async (view) => {
    const pos = view.state.selection.main.head;
    let got;
    try {
      got = await bridge.ask('signature', { text: view.state.doc.toString(), position: toPosition(view.state.doc, pos) });
    } catch (_) { got = null; }
    const s = got && got.signatures;
    view.dispatch({ effects: setSig.of(s && s.items && s.items.length ? { pos, ...s } : null) });
    return true;
  };
  const sigWatch = EditorView.updateListener.of((u) => {
    if (!u.docChanged) {
      if (u.selectionSet && u.state.field(sigField)) {
        const head = u.state.selection.main.head;
        const line = u.state.doc.lineAt(head);
        if (!line.text.slice(0, head - line.from).includes('(')) u.view.dispatch({ effects: setSig.of(null) });
      }
      return;
    }
    let typed = '';
    u.transactions.forEach((tr) => tr.changes.iterChanges((_a, _b, _c, _d, ins) => { typed += ins.toString(); }));
    if (/[(,]$/.test(typed)) askSignature(u.view);
    else if (/\)$/.test(typed)) u.view.dispatch({ effects: setSig.of(null) });
  });

  const at = (view) => ({ text: view.state.doc.toString(), position: toPosition(view.state.doc, view.state.selection.main.head) });
  const keys = keymap.of([
    { key: 'F12', preventDefault: true, run: (view) => { bridge.definition?.(view, at(view)); return true; } },
    { key: 'Mod-F12', preventDefault: true, run: (view) => { bridge.definition?.(view, at(view), 'implementation'); return true; } },
    { key: 'Shift-F12', preventDefault: true, run: (view) => { bridge.references?.(view, at(view)); return true; } },
    { key: 'F2', preventDefault: true, run: (view) => { bridge.rename?.(view, at(view)); return true; } },
    { key: 'Shift-Alt-f', preventDefault: true, run: (view) => { bridge.format?.(view); return true; } },
    { key: 'Mod-.', preventDefault: true, run: (view) => { bridge.quickFix?.(view, at(view)); return true; } },
    { key: 'Mod-Shift-Space', preventDefault: true, run: askSignature },
    { key: 'Escape', run: (view) => {
      if (!view.state.field(sigField)) return false;
      view.dispatch({ effects: setSig.of(null) });
      return true;
    } },
  ]);

  return [
    lint,
    cm.lint.lintGutter(),
    EditorState.languageData.of(() => [{ autocomplete: complete }]),
    hover,
    sigField,
    sigWatch,
    cm.state.Prec.high(keys),
  ];
}

/** The Problems list's rows: files with errors first, each file's problems by line. */
export function problemRows(files) {
  const rank = { error: 0, warning: 1, info: 2, hint: 3 };
  const out = [];
  const entries = Object.entries(files || {}).map(([path, list]) => ({
    path, list: [...list].sort((a, b) => (rank[a.severity] - rank[b.severity])
      || (((a.range || {}).start || {}).line - ((b.range || {}).start || {}).line)),
    errors: list.filter((d) => d.severity === 'error').length,
    warnings: list.filter((d) => d.severity === 'warning').length,
  })).filter((f) => f.list.length);
  entries.sort((a, b) => (b.errors - a.errors) || (b.warnings - a.warnings) || a.path.localeCompare(b.path));
  for (const f of entries) {
    out.push({ kind: 'file', path: f.path, errors: f.errors, warnings: f.warnings });
    for (const d of f.list) {
      const s = (d.range || {}).start || {};
      out.push({ kind: 'problem', path: f.path, severity: d.severity, message: d.message,
        source: d.source || '', line: (s.line || 0) + 1, column: (s.character || 0) + 1, start: s });
    }
  }
  return out;
}

/** "3 errors, 1 warning" — or "" when there are none. */
export function problemCount(files) {
  let e = 0;
  let w = 0;
  for (const list of Object.values(files || {})) {
    for (const d of list) { if (d.severity === 'error') e += 1; else if (d.severity === 'warning') w += 1; }
  }
  const parts = [];
  if (e) parts.push(`${e} error${e === 1 ? '' : 's'}`);
  if (w) parts.push(`${w} warning${w === 1 ? '' : 's'}`);
  return { errors: e, warnings: w, label: parts.join(', ') };
}
