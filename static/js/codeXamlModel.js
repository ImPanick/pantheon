// SPDX-License-Identifier: AGPL-3.0-or-later
//
// `code-ide` P35 (`B2646`–`B2648`): the Design tab for XAML (`.xaml` for WPF
// and MAUI, `.axaml` for Avalonia). The plan: "a drawn preview of the common
// controls (Grid, StackPanel, Button, TextBox, Label and so on) with drag,
// drop, Grid rows and columns and a properties panel writing XAML", and, said
// plainly, "WPF can't render on Linux, so WPF files get Pantheon's own
// drawing of the controls".
//
// XAML is read by the editor's XML parser, so `codeDesignModel.js`'s elements,
// attributes, inserts, moves and removals work on it unchanged; this file adds
// what is XAML's own: the canvas (each control drawn as the HTML closest to
// it, marked by where it starts in the file, `data-pd`, so picking and
// dropping work as they do for a page), Grid rows and columns read from and
// written to either form (`RowDefinitions="Auto,*"`, which Avalonia takes, or
// `<Grid.RowDefinitions>`, which every XAML takes), the palette, and the
// properties the panel offers. The file stays the source of truth.

import * as D from './codeDesignModel.js';

export const XAML = /\.(xaml|axaml)$/i;

/** `avalonia`, `maui` or `wpf`, from the file's name and its namespaces. */
export function dialect(path, text) {
  const t = String(text || '').slice(0, 4000);
  if (/\.axaml$/i.test(String(path || '')) || /avaloniaui/i.test(t)) return 'avalonia';
  if (/schemas\.microsoft\.com\/dotnet\/20\d\d\/maui/i.test(t)) return 'maui';
  return 'wpf';
}

const PANELS = new Set(['grid', 'stackpanel', 'wrappanel', 'dockpanel', 'canvas', 'border',
  'scrollviewer', 'panel', 'uniformgrid', 'viewbox', 'listbox', 'listview', 'tabcontrol',
  'tabitem', 'expander', 'groupbox', 'window', 'usercontrol', 'page', 'contentpage', 'contentview',
  'verticalstacklayout', 'horizontalstacklayout', 'flexlayout', 'relativepanel', 'menu', 'menuitem',
  'contentcontrol', 'headeredcontentcontrol', 'splitview', 'relativelayout', 'absolutelayout',
  'stacklayout', 'frame']);

/** Whether a control holds others, so a drop on it can go inside. */
export function isPanel(tag) {
  return PANELS.has(String(tag || '').toLowerCase());
}

/** A property element (`<Grid.RowDefinitions>`): not drawn as a control. */
export function isProperty(el) {
  return !!el && String(el.rawTag).includes('.');
}

function _decode(v) {
  return String(v == null ? '' : v).replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"')
    .replace(/&apos;/g, "'").replace(/&#x([0-9a-f]+);/gi, (_, h) => String.fromCodePoint(parseInt(h, 16)))
    .replace(/&#(\d+);/g, (_, n) => String.fromCodePoint(+n)).replace(/&amp;/g, '&');
}

function _esc(v) {
  return String(v).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

/** An attribute's value, decoded, by its XAML name (case kept). */
export function get(el, name) {
  const a = el && el.attrs.find((x) => x.name === name);
  return a ? _decode(a.value) : null;
}

/** `{Binding Name}`, `{StaticResource X}`: worked out at run time. */
export function isMarkup(v) {
  return /^\s*\{(?!\})[\s\S]*\}\s*$/.test(String(v || ''));
}

// ── sizes, thicknesses and brushes, as CSS ─────────────────────────────────

/** One Grid track: `Auto`, `*`, `2*`, `100` → `auto`, `1fr`, `2fr`, `100px`. */
export function track(v) {
  const s = String(v || '').trim();
  if (!s || /^auto$/i.test(s)) return 'auto';
  const star = /^(\d*\.?\d*)\*$/.exec(s);
  if (star) return `minmax(0, ${star[1] ? +star[1] : 1}fr)`;
  return /^\d*\.?\d+$/.test(s) ? `${+s}px` : 'auto';
}

/** `4` / `4,8` / `1,2,3,4` (left, top, right, bottom) as CSS's top right bottom left. */
export function thickness(v) {
  const n = String(v || '').split(/[\s,]+/).filter(Boolean).map((x) => (/^-?\d*\.?\d+$/.test(x) ? +x : null));
  if (!n.length || n.some((x) => x === null)) return null;
  const [l, t, r, b] = n.length === 1 ? [n[0], n[0], n[0], n[0]] : n.length === 2 ? [n[0], n[1], n[0], n[1]] : n.length === 4 ? n : [];
  return l === undefined ? null : `${t}px ${r}px ${b}px ${l}px`;
}

/** A XAML brush as a CSS colour: a name, `#RGB`, `#ARGB`, `#RRGGBB`, `#AARRGGBB`. */
export function brush(v) {
  const s = String(v || '').trim();
  if (!s || isMarkup(s)) return null;
  const h = /^#([0-9a-f]{3,8})$/i.exec(s);
  if (h) {
    const x = h[1];
    if (x.length === 3 || x.length === 6) return `#${x}`;
    if (x.length === 4) return `#${x.slice(1)}${x[0]}${x[0]}`;
    if (x.length === 8) return `#${x.slice(2)}${x.slice(0, 2)}`;
    return null;
  }
  return /^[A-Za-z]+$/.test(s) ? s.toLowerCase() : null;
}

const _px = (v) => (/^\d*\.?\d+$/.test(String(v || '').trim()) ? `${+v}px` : null);

const H_ALIGN = { left: 'start', center: 'center', right: 'end', stretch: 'stretch' };
const V_ALIGN = { top: 'start', center: 'center', bottom: 'end', stretch: 'stretch' };

/** The CSS every control takes from its common properties. */
function _common(el, parent) {
  const css = [];
  const w = _px(get(el, 'Width') || get(el, 'WidthRequest'));
  const h = _px(get(el, 'Height') || get(el, 'HeightRequest'));
  if (w) css.push(`width:${w}`);
  if (h) css.push(`height:${h}`);
  for (const [p, c] of [['MinWidth', 'min-width'], ['MinHeight', 'min-height'], ['MaxWidth', 'max-width'], ['MaxHeight', 'max-height']]) {
    const v = _px(get(el, p));
    if (v) css.push(`${c}:${v}`);
  }
  const m = thickness(get(el, 'Margin'));
  if (m) css.push(`margin:${m}`);
  const pad = thickness(get(el, 'Padding'));
  if (pad) css.push(`padding:${pad}`);
  const bg = brush(get(el, 'Background') || get(el, 'BackgroundColor') || get(el, 'Fill'));
  if (bg) css.push(`background:${bg}`);
  const fg = brush(get(el, 'Foreground') || get(el, 'TextColor'));
  if (fg) css.push(`color:${fg}`);
  const bb = brush(get(el, 'BorderBrush') || get(el, 'Stroke'));
  const bt = thickness(get(el, 'BorderThickness') || get(el, 'StrokeThickness'));
  if (bb || bt) css.push(`border-style:solid;border-color:${bb || 'currentColor'};border-width:${bt || '1px'}`);
  const cr = thickness(get(el, 'CornerRadius'));
  if (cr) css.push(`border-radius:${cr.split(' ')[0]}`);
  const fs = _px(get(el, 'FontSize'));
  if (fs) css.push(`font-size:${fs}`);
  const fw = String(get(el, 'FontWeight') || '').toLowerCase();
  const W = { thin: 100, extralight: 200, light: 300, normal: 400, regular: 400, medium: 500, semibold: 600, bold: 700, extrabold: 800, black: 900 };
  if (W[fw]) css.push(`font-weight:${W[fw]}`);
  if (/^italic$/i.test(get(el, 'FontStyle') || '')) css.push('font-style:italic');
  const op = get(el, 'Opacity');
  if (op && /^\d*\.?\d+$/.test(op)) css.push(`opacity:${+op}`);
  const vis = String(get(el, 'Visibility') || get(el, 'IsVisible') || '');
  if (/^(collapsed|hidden|false)$/i.test(vis)) css.push('display:none');
  const ha = H_ALIGN[String(get(el, 'HorizontalAlignment') || get(el, 'HorizontalOptions') || '').toLowerCase()];
  const va = V_ALIGN[String(get(el, 'VerticalAlignment') || get(el, 'VerticalOptions') || '').toLowerCase()];
  const ptag = parent ? parent.tag : '';
  if (ptag === 'grid') {
    if (ha) css.push(`justify-self:${ha}`);
    if (va) css.push(`align-self:${va}`);
    const r = +get(el, 'Grid.Row') || 0;
    const c = +get(el, 'Grid.Column') || 0;
    const rs = Math.max(1, +get(el, 'Grid.RowSpan') || 1);
    const cs = Math.max(1, +get(el, 'Grid.ColumnSpan') || 1);
    css.push(`grid-row:${r + 1} / span ${rs};grid-column:${c + 1} / span ${cs}`);
  } else if (ptag === 'stackpanel' || ptag === 'verticalstacklayout' || ptag === 'horizontalstacklayout' || ptag === 'stacklayout') {
    const across = /horizontal/i.test(parent.orientation || '') ? va : ha;
    if (across) css.push(`align-self:${across === 'start' ? 'flex-start' : across === 'end' ? 'flex-end' : across}`);
  } else if (ptag === 'canvas') {
    const l = _px(get(el, 'Canvas.Left'));
    const t = _px(get(el, 'Canvas.Top'));
    css.push(`position:absolute;left:${l || '0px'};top:${t || '0px'}`);
  } else if (ptag === 'dockpanel') {
    const dock = String(get(el, 'DockPanel.Dock') || '').toLowerCase();
    css.push(dock === 'top' ? 'order:-2' : dock === 'bottom' ? 'order:2' : dock === 'left' ? 'order:-1;align-self:flex-start' : dock === 'right' ? 'order:1;align-self:flex-end' : 'flex:1 1 auto');
  } else if (ha && ha !== 'stretch') {
    css.push(`align-self:${ha === 'start' ? 'flex-start' : ha === 'end' ? 'flex-end' : 'center'}`);
  }
  if (!/^(true|)$/i.test(String(get(el, 'IsEnabled') || ''))) css.push('opacity:.5');
  return css;
}

// ── Grid rows and columns ──────────────────────────────────────────────────

/** A Grid's rows (`which` = `Row`) or columns (`Column`): `{sizes, attr, block}`,
 *  where `attr` is the attribute they came from and `block` the property element. */
export function gridDefs(els, grid, which) {
  const attrName = `${which}Definitions`;
  const a = grid.attrs.find((x) => x.name === attrName);
  if (a) return { sizes: _decode(a.value).split(/[\s,]+/).filter(Boolean), attr: a, block: null };
  const tag = `${grid.rawTag}.${attrName}`;
  const block = els.find((e) => e.rawTag === tag && e.from > grid.from && e.to <= grid.to
    && !els.some((x) => x !== grid && x.tag === 'grid' && x.from > grid.from && x.from < e.from && x.to >= e.to));
  if (!block) return { sizes: [], attr: null, block: null };
  const key = which === 'Row' ? 'Height' : 'Width';
  const sizes = els.filter((e) => e.rawTag === `${which}Definition` && e.from > block.from && e.to <= block.to)
    .map((e) => get(e, key) || '*');
  return { sizes, attr: null, block };
}

/** `Auto, *, 2*, 100` as a clean list, or null when one is not a size. */
export function sizesFrom(text) {
  const list = String(text || '').split(/[\s,]+/).filter(Boolean);
  return list.every((s) => /^(auto|\d*\.?\d*\*|\d*\.?\d+)$/i.test(s))
    ? list.map((s) => (/^auto$/i.test(s) ? 'Auto' : s)) : null;
}

/**
 * The change that gives `grid` these rows or columns, in the form the file
 * already uses: the attribute (Avalonia) where there is one or the file is
 * Avalonia's, else `<Grid.RowDefinitions>` (every XAML). An empty list takes
 * them off. Null when a size is not a size.
 */
export function setGridDefs(state, els, grid, which, sizes, kind = 'wpf') {
  const list = Array.isArray(sizes) ? sizes : sizesFrom(sizes);
  if (!grid || !list) return null;
  const now = gridDefs(els, grid, which);
  const name = `${which}Definitions`;
  if (now.attr || (kind === 'avalonia' && !now.block)) {
    return D.setAttr(grid, name, list.length ? list.join(',') : null);
  }
  const key = which === 'Row' ? 'Height' : 'Width';
  const pre = /^[ \t]*/.exec(state.doc.lineAt(grid.from).text)[0];
  const inner = `${pre}    `;
  const block = list.length
    ? `<${grid.rawTag}.${name}>\n${list.map((s) => `${inner}<${which}Definition ${key}="${s}"/>`).join('\n')}\n${pre}  </${grid.rawTag}.${name}>`
    : '';
  if (now.block) {
    if (!block) return D.remove(state, now.block);
    return { from: now.block.from, to: now.block.to, insert: block };
  }
  if (!block || grid.selfClosing) return null;
  // First inside the Grid, where Visual Studio puts them.
  return { from: grid.innerFrom, insert: `\n${pre}  ${block}` };
}

// ── the canvas ─────────────────────────────────────────────────────────────

const CANVAS_CSS = `<style data-pd-css>
html,body{margin:0;background:#e9e9ef;font:13px/1.35 system-ui,-apple-system,"Segoe UI",sans-serif;color:#1b1b1f}
body{padding:16px}
.xw-window{background:#fff;border:1px solid #c6c6cf;border-radius:6px;box-shadow:0 6px 24px rgba(0,0,0,.12);overflow:hidden;display:flex;flex-direction:column;max-width:100%}
.xw-title{padding:6px 10px;background:#f4f4f7;border-bottom:1px solid #dedee5;font-size:12px;color:#55555f}
.xw-root{flex:1 1 auto;display:flex;flex-direction:column;min-height:40px;position:relative}
.xw-root>*{flex:1 1 auto}
.xw-grid{display:grid;min-height:24px}
.xw-stack{display:flex;flex-direction:column}
.xw-stack.h{flex-direction:row}
.xw-wrap{display:flex;flex-wrap:wrap}
.xw-dock{display:flex;flex-direction:column;min-height:24px}
.xw-canvas{position:relative;min-height:60px}
.xw-scroll{overflow:auto}
.xw-panel{min-height:16px}
button.xw{font:inherit;padding:4px 12px;border:1px solid #b9b9c4;border-radius:4px;background:#f6f6f9;color:inherit}
input.xw,select.xw{font:inherit;padding:4px 6px;border:1px solid #b9b9c4;border-radius:4px;background:#fff;color:inherit;min-width:60px}
label.xw-check{display:inline-flex;align-items:center;gap:6px}
.xw-image{display:inline-flex;align-items:center;justify-content:center;min-width:48px;min-height:32px;border:1px dashed #9a9aa6;color:#6a6a75;font-size:11px;padding:4px}
.xw-list{border:1px solid #b9b9c4;border-radius:4px;background:#fff;min-height:32px}
.xw-list>*{padding:4px 8px}
.xw-tabs{display:flex;gap:2px;border-bottom:1px solid #c6c6cf;margin-bottom:6px}
.xw-tab{padding:4px 10px;font-size:12px;color:#55555f}
.xw-tab.on{color:inherit;border-bottom:2px solid #3a66d8}
.xw-exp-h{padding:4px 6px;font-weight:600;border-bottom:1px solid #dedee5}
.xw-menu{display:flex;gap:2px;background:#f4f4f7;padding:2px}
.xw-menu>*{padding:3px 8px}
.xw-group{border:1px solid #c6c6cf;border-radius:4px;padding:8px}
.xw-group>.xw-legend{font-size:12px;color:#55555f;margin:-2px 0 6px}
[data-pd-component]{display:block;border:1px dashed #9a9aa6;border-radius:4px;padding:6px 8px;margin:2px 0;min-height:20px}
[data-pd-component]::before{content:attr(data-pd-component);display:block;font:600 11px system-ui,sans-serif;color:#6a6a75;margin-bottom:4px}
[data-pd-expr]{color:#6a6a75;font-family:ui-monospace,monospace;font-size:.9em}
</style>`;

/** The text a control shows: its inner text or its Content / Text / Header. */
function _textOf(state, el, kids, name = null) {
  const v = name ? get(el, name) : (get(el, 'Content') ?? get(el, 'Text'));
  if (v != null) return isMarkup(v) ? `<span data-pd-expr>${_esc(v)}</span>` : _esc(v);
  if (!kids.length && el.closed && !el.selfClosing) {
    const t = state.doc.sliceString(el.innerFrom, el.innerTo).trim();
    if (t && !t.includes('<')) return _esc(_decode(t));
  }
  return '';
}

/** Builds the nesting the flat element list leaves out. */
function _nest(els) {
  const roots = [];
  const stack = [];
  for (const e of els) {
    const node = { el: e, kids: [] };
    while (stack.length && !(e.from >= stack[stack.length - 1].el.from && e.to <= stack[stack.length - 1].el.to)) stack.pop();
    if (stack.length) stack[stack.length - 1].kids.push(node);
    else roots.push(node);
    stack.push(node);
  }
  return roots;
}

/**
 * The page the canvas draws for a XAML file: every control as the HTML
 * closest to it, marked with where it starts in the file (`data-pd`), a
 * control that holds nothing more marked a leaf (`data-pd-leaf`, so a drop on
 * it goes beside it), a Grid with its rows and columns (`data-pd-grid`, so a
 * drop names the cell). A control Pantheon does not know is a labelled box
 * around what it holds; a binding shows as itself.
 */
export function canvasHtml(cm, state, path) {
  const els = D.elements(cm, state);
  const kind = dialect(path, state.doc.sliceString(0, Math.min(state.doc.length, 4000)));
  const roots = _nest(els);
  const draw = (node, parent) => {
    const { el, kids: all } = node;
    if (isProperty(el)) return '';
    const kids = all.filter((k) => !isProperty(k.el));
    const css = _common(el, parent);
    const at = ` data-pd="${el.from}"`;
    const st = (more = []) => {
      const s = [...more, ...css].join(';');
      return s ? ` style="${_esc(s)}"` : '';
    };
    const me = { tag: el.tag, orientation: get(el, 'Orientation') };
    const inner = () => kids.map((k) => draw(k, me)).join('');
    const leaf = ` data-pd-leaf`;
    switch (el.tag) {
      case 'window': case 'usercontrol': case 'page': case 'contentpage': case 'contentview': {
        const title = get(el, 'Title');
        const w = _px(get(el, 'Width') || get(el, 'd:DesignWidth') || get(el, 'Design.Width')) || (el.tag === 'window' ? '640px' : '100%');
        const h = _px(get(el, 'Height') || get(el, 'd:DesignHeight') || get(el, 'Design.Height'));
        const bg = brush(get(el, 'Background') || get(el, 'BackgroundColor'));
        const box = [`width:${w}`, h ? `height:${h}` : 'min-height:200px', bg ? `background:${bg}` : ''].filter(Boolean).join(';');
        const bar = el.tag === 'window' ? `<div class="xw-title">${_esc(title || 'Window')}</div>` : '';
        const pad = thickness(get(el, 'Padding'));
        return `<div class="xw-window"${at} style="${_esc(box)}">${bar}<div class="xw-root"${pad ? ` style="padding:${pad}"` : ''}>${inner() || _textOf(state, el, kids)}</div></div>`;
      }
      case 'grid': {
        const rows = gridDefs(els, el, 'Row').sizes;
        const cols = gridDefs(els, el, 'Column').sizes;
        const more = [`grid-template-rows:${rows.length ? rows.map(track).join(' ') : 'minmax(0,1fr)'}`,
          `grid-template-columns:${cols.length ? cols.map(track).join(' ') : 'minmax(0,1fr)'}`];
        const gap = [_px(get(el, 'RowSpacing')), _px(get(el, 'ColumnSpacing'))];
        if (gap[0]) more.push(`row-gap:${gap[0]}`);
        if (gap[1]) more.push(`column-gap:${gap[1]}`);
        return `<div class="xw-grid" data-pd-grid${at}${st(more)}>${inner()}</div>`;
      }
      case 'stackpanel': case 'verticalstacklayout': case 'horizontalstacklayout': case 'stacklayout': {
        const h = el.tag === 'horizontalstacklayout' || /horizontal/i.test(get(el, 'Orientation') || '');
        const gap = _px(get(el, 'Spacing'));
        return `<div class="xw-stack${h ? ' h' : ''}"${at}${st(gap ? [`gap:${gap}`] : [])}>${inner()}</div>`;
      }
      case 'wrappanel': case 'flexlayout': return `<div class="xw-wrap"${at}${st()}>${inner()}</div>`;
      case 'dockpanel': return `<div class="xw-dock"${at}${st()}>${inner()}</div>`;
      case 'canvas': case 'absolutelayout': return `<div class="xw-canvas"${at}${st()}>${inner()}</div>`;
      case 'scrollviewer': return `<div class="xw-scroll"${at}${st()}>${inner()}</div>`;
      case 'border': case 'panel': case 'viewbox': case 'contentcontrol': case 'frame': case 'uniformgrid': case 'relativepanel':
        return `<div class="xw-panel"${at}${st(el.tag === 'uniformgrid' ? [`display:grid;grid-template-columns:repeat(${Math.max(1, +get(el, 'Columns') || 2)},1fr)`] : [])}>${inner() || _textOf(state, el, kids)}</div>`;
      case 'button': case 'togglebutton': case 'repeatbutton': case 'splitbutton': case 'dropdownbutton':
        return `<button class="xw" type="button"${at}${leaf}${st()}>${_textOf(state, el, kids) || inner() || '&#8203;'}</button>`;
      case 'textblock': case 'selectabletextblock': case 'run':
        return `<span${at}${leaf}${st(['display:block', /wrap/i.test(get(el, 'TextWrapping') || '') ? 'white-space:normal' : 'white-space:pre'])}>${_textOf(state, el, kids) || '&#8203;'}</span>`;
      case 'label':
        return `<label${at}${leaf}${st(['display:block'])}>${_textOf(state, el, kids) || '&#8203;'}</label>`;
      case 'textbox': case 'passwordbox': case 'autocompletebox': case 'numericupdown': case 'datepicker': case 'calendardatepicker': case 'timepicker': case 'entry': case 'editor': {
        const type = el.tag === 'passwordbox' ? 'password' : el.tag === 'numericupdown' ? 'number' : /date/.test(el.tag) ? 'date' : 'text';
        const value = get(el, 'Text') ?? get(el, 'Value') ?? '';
        const hint = get(el, 'Watermark') ?? get(el, 'PlaceholderText') ?? get(el, 'Placeholder') ?? '';
        const multi = /^true$/i.test(get(el, 'AcceptsReturn') || '') || el.tag === 'editor';
        if (multi) return `<textarea class="xw"${at}${leaf} readonly placeholder="${_esc(hint)}"${st()}>${_esc(isMarkup(value) ? '' : value)}</textarea>`;
        return `<input class="xw" type="${type}"${at}${leaf} readonly value="${_esc(isMarkup(value) ? '' : value)}" placeholder="${_esc(isMarkup(value) ? value : hint)}"${st()}>`;
      }
      case 'checkbox': case 'radiobutton': case 'toggleswitch': case 'switch': {
        const on = /^true$/i.test(get(el, 'IsChecked') || get(el, 'IsToggled') || '');
        const type = el.tag === 'radiobutton' ? 'radio' : 'checkbox';
        return `<label class="xw-check"${at}${leaf}${st()}><input type="${type}" tabindex="-1"${on ? ' checked' : ''} onclick="return false">${_textOf(state, el, kids) || _esc(get(el, 'OnContent') || '')}</label>`;
      }
      case 'combobox': case 'picker': {
        const items = kids.map((k) => _textOf(state, k.el, k.kids)).filter(Boolean);
        const hint = get(el, 'PlaceholderText') ?? get(el, 'Title');
        const opts = (items.length ? items : [hint ? _esc(hint) : '']).map((t) => `<option>${t}</option>`).join('');
        return `<select class="xw" tabindex="-1"${at}${leaf}${st()}>${opts}</select>`;
      }
      case 'listbox': case 'listview': case 'itemscontrol': case 'collectionview':
        return `<div class="xw-list"${at}${st()}>${kids.map((k) => (k.el.tag.endsWith('item')
          ? `<div data-pd="${k.el.from}" data-pd-leaf>${_textOf(state, k.el, k.kids) || '&#8203;'}</div>` : draw(k, me))).join('')}</div>`;
      case 'image':
        return `<span class="xw-image"${at}${leaf}${st()}>${_esc(`Image ${get(el, 'Source') || ''}`.trim())}</span>`;
      case 'slider': {
        const min = get(el, 'Minimum') || '0';
        const max = get(el, 'Maximum') || '100';
        const v = get(el, 'Value') || min;
        return `<input class="xw" type="range" tabindex="-1"${at}${leaf} min="${_esc(min)}" max="${_esc(max)}" value="${_esc(isMarkup(v) ? min : v)}"${st()}>`;
      }
      case 'progressbar': {
        const v = get(el, 'Value') || get(el, 'Progress') || '0';
        return `<progress${at}${leaf} max="${_esc(get(el, 'Maximum') || (el.tag === 'progressbar' && get(el, 'Progress') ? '1' : '100'))}" value="${_esc(isMarkup(v) ? '0' : v)}"${st(['width:100%'])}></progress>`;
      }
      case 'separator': return `<hr${at}${leaf}${st(['width:100%'])}>`;
      case 'rectangle': case 'ellipse': case 'boxview':
        return `<div${at}${leaf}${st([el.tag === 'ellipse' ? 'border-radius:50%' : '', 'min-width:8px;min-height:8px'].filter(Boolean))}></div>`;
      case 'tabcontrol': case 'tabview': {
        const tabs = kids.filter((k) => k.el.tag === 'tabitem');
        const on = Math.max(0, tabs.findIndex((k) => /^true$/i.test(get(k.el, 'IsSelected') || '')));
        const strip = tabs.map((k, i) => `<span class="xw-tab${i === on ? ' on' : ''}" data-pd="${k.el.from}" data-pd-leaf>${_textOf(state, k.el, [], 'Header') || 'Tab'}</span>`).join('');
        const body = tabs[on] ? tabs[on].kids.filter((k) => !isProperty(k.el)).map((k) => draw(k, { tag: 'tabitem' })).join('') : '';
        return `<div${at}${st()}><div class="xw-tabs">${strip}</div><div>${body}</div></div>`;
      }
      case 'expander': case 'groupbox': {
        const head = _textOf(state, el, [], 'Header');
        return el.tag === 'groupbox'
          ? `<div class="xw-group"${at}${st()}><div class="xw-legend">${head}</div>${inner()}</div>`
          : `<div${at}${st()}><div class="xw-exp-h">${head || 'Expander'}</div>${/^true$/i.test(get(el, 'IsExpanded') || '') ? inner() : ''}</div>`;
      }
      case 'menu':
        return `<div class="xw-menu"${at}${st()}>${kids.map((k) => `<span data-pd="${k.el.from}" data-pd-leaf>${_textOf(state, k.el, [], 'Header') || 'Menu'}</span>`).join('')}</div>`;
      default:
        return `<div data-pd-component="${_esc(el.rawTag)}"${at}${st()}>${inner() || _textOf(state, el, kids)}</div>`;
    }
  };
  const body = roots.map((r) => draw(r, null)).join('\n');
  return `<!doctype html><html><head><meta charset="utf-8">${CANVAS_CSS}</head><body data-xaml="${kind}">${body}</body></html>`;
}

// ── the palette and the properties ─────────────────────────────────────────

/** What can be dragged onto a XAML canvas, by group, for its dialect. */
export function palette(kind = 'wpf') {
  const av = kind === 'avalonia';
  const grid = av ? '<Grid RowDefinitions="Auto,*" ColumnDefinitions="*,*">\n</Grid>'
    : '<Grid>\n  <Grid.RowDefinitions>\n    <RowDefinition Height="Auto"/>\n    <RowDefinition Height="*"/>\n  </Grid.RowDefinitions>\n  <Grid.ColumnDefinitions>\n    <ColumnDefinition Width="*"/>\n    <ColumnDefinition Width="*"/>\n  </Grid.ColumnDefinitions>\n</Grid>';
  return [
    { group: 'Layout', items: [
      { id: 'x-grid', label: 'Grid', html: grid },
      { id: 'x-stack', label: 'StackPanel', html: av ? '<StackPanel Spacing="8">\n</StackPanel>' : '<StackPanel>\n</StackPanel>' },
      { id: 'x-hstack', label: 'StackPanel (row)', html: av ? '<StackPanel Orientation="Horizontal" Spacing="8">\n</StackPanel>' : '<StackPanel Orientation="Horizontal">\n</StackPanel>' },
      { id: 'x-dock', label: 'DockPanel', html: '<DockPanel>\n</DockPanel>' },
      { id: 'x-wrap', label: 'WrapPanel', html: '<WrapPanel>\n</WrapPanel>' },
      { id: 'x-border', label: 'Border', html: '<Border BorderBrush="Gray" BorderThickness="1" CornerRadius="4" Padding="8">\n</Border>' },
      { id: 'x-scroll', label: 'ScrollViewer', html: '<ScrollViewer>\n</ScrollViewer>' },
      { id: 'x-canvas', label: 'Canvas', html: '<Canvas>\n</Canvas>' },
    ] },
    { group: 'Controls', items: [
      { id: 'x-button', label: 'Button', html: '<Button Content="Button"/>' },
      { id: 'x-textblock', label: 'TextBlock', html: '<TextBlock Text="Text"/>' },
      { id: 'x-label', label: 'Label', html: '<Label Content="Label"/>' },
      { id: 'x-textbox', label: 'TextBox', html: av ? '<TextBox Watermark="Type here"/>' : '<TextBox Text=""/>' },
      { id: 'x-check', label: 'CheckBox', html: '<CheckBox Content="Check box"/>' },
      { id: 'x-radio', label: 'RadioButton', html: '<RadioButton Content="Option"/>' },
      { id: 'x-combo', label: 'ComboBox', html: '<ComboBox>\n  <ComboBoxItem Content="First"/>\n  <ComboBoxItem Content="Second"/>\n</ComboBox>' },
      { id: 'x-list', label: 'ListBox', html: '<ListBox>\n  <ListBoxItem Content="First"/>\n  <ListBoxItem Content="Second"/>\n</ListBox>' },
      { id: 'x-slider', label: 'Slider', html: '<Slider Minimum="0" Maximum="100" Value="50"/>' },
      { id: 'x-progress', label: 'ProgressBar', html: '<ProgressBar Minimum="0" Maximum="100" Value="40" Height="8"/>' },
      { id: 'x-image', label: 'Image', html: '<Image Source="" Width="64" Height="64"/>' },
      { id: 'x-sep', label: 'Separator', html: '<Separator/>' },
      { id: 'x-tabs', label: 'TabControl', html: '<TabControl>\n  <TabItem Header="First">\n  </TabItem>\n  <TabItem Header="Second">\n  </TabItem>\n</TabControl>' },
      ...(av ? [{ id: 'x-toggle', label: 'ToggleSwitch', html: '<ToggleSwitch Content="Switch"/>' }] : []),
    ] },
  ];
}

const ALIGN_H = ['Left', 'Center', 'Right', 'Stretch'];
const ALIGN_V = ['Top', 'Center', 'Bottom', 'Stretch'];
const COLORS = ['Transparent', 'White', 'Black', 'Gray', 'LightGray', 'DarkGray', 'Red', 'Green', 'Blue', 'Orange', 'SteelBlue', 'WhiteSmoke'];

/** The groups of properties the panel shows for `el` inside `parent`. */
export function propertyGroups(el, parent, kind = 'wpf') {
  const pt = parent ? parent.tag : '';
  const groups = [];
  const layout = [
    { name: 'Width' }, { name: 'Height' }, { name: 'Margin', hint: '8 or 8,4 or 8,4,8,4' },
    { name: 'Padding', hint: '8 or 8,4 or 8,4,8,4' },
    { name: 'HorizontalAlignment', list: ALIGN_H }, { name: 'VerticalAlignment', list: ALIGN_V },
  ];
  groups.push({ group: 'Layout', props: layout });
  if (pt === 'grid') {
    groups.push({ group: 'Grid cell', props: [{ name: 'Grid.Row', hint: '0' }, { name: 'Grid.Column', hint: '0' },
      { name: 'Grid.RowSpan', hint: '1' }, { name: 'Grid.ColumnSpan', hint: '1' }] });
  } else if (pt === 'dockpanel') {
    groups.push({ group: 'Dock', props: [{ name: 'DockPanel.Dock', list: ['Top', 'Bottom', 'Left', 'Right'] }] });
  } else if (pt === 'canvas') {
    groups.push({ group: 'Position', props: [{ name: 'Canvas.Left' }, { name: 'Canvas.Top' }] });
  }
  if (el.tag === 'stackpanel') {
    groups.push({ group: 'Stack', props: [{ name: 'Orientation', list: ['Vertical', 'Horizontal'] },
      ...(kind === 'avalonia' ? [{ name: 'Spacing' }] : [])] });
  }
  groups.push({ group: 'Look', props: [
    { name: 'Background', list: COLORS }, { name: 'Foreground', list: COLORS },
    { name: 'BorderBrush', list: COLORS }, { name: 'BorderThickness' }, { name: 'CornerRadius' },
    { name: 'FontSize' }, { name: 'FontWeight', list: ['Normal', 'Medium', 'SemiBold', 'Bold'] }, { name: 'Opacity' },
  ] });
  groups.push({ group: 'Behaviour', props: [
    { name: 'IsEnabled', list: ['True', 'False'] },
    kind === 'avalonia' ? { name: 'IsVisible', list: ['True', 'False'] } : { name: 'Visibility', list: ['Visible', 'Hidden', 'Collapsed'] },
    { name: kind === 'avalonia' ? 'ToolTip.Tip' : 'ToolTip' },
  ] });
  return groups;
}

/** Which attribute holds the control's words, when it has some. */
export function wordsAttr(el) {
  const t = el ? el.tag : '';
  if (/^(textblock|selectabletextblock|textbox|run)$/.test(t)) return 'Text';
  if (/^(tabitem|expander|groupbox|menuitem)$/.test(t)) return 'Header';
  if (/^(window)$/.test(t)) return 'Title';
  if (/^(button|togglebutton|repeatbutton|label|checkbox|radiobutton|toggleswitch|comboboxitem|listboxitem)$/.test(t)) return 'Content';
  return null;
}

/** The control `el` sits in (property elements passed over), or null. */
export function parentOf(els, el) {
  let best = null;
  for (const e of els) {
    if (e === el || isProperty(e) || !(e.from < el.from && e.to >= el.to)) continue;
    if (!best || e.from > best.from) best = e;
  }
  return best;
}

/** Where an addition goes with nothing picked: inside the first panel. */
export function home(els) {
  const root = els.find((e) => !isProperty(e));
  if (!root) return null;
  const first = els.find((e) => e !== root && !isProperty(e) && parentOf(els, e) === root);
  return first && isPanel(first.tag) && !first.selfClosing ? first : root;
}

/** The snippet with its Grid cell, when it is dropped into a cell past the first. */
export function inCell(snippet, cell) {
  if (!cell || (!(cell.row > 0) && !(cell.col > 0))) return snippet;
  const bits = [];
  if (cell.row > 0) bits.push(`Grid.Row="${cell.row | 0}"`);
  if (cell.col > 0) bits.push(`Grid.Column="${cell.col | 0}"`);
  return String(snippet).replace(/^<([A-Za-z][\w.:]*)/, `<$1 ${bits.join(' ')}`);
}

/** The project file a XAML file belongs to (the nearest `.csproj` above it), or null. */
export function projectFileFor(files, path) {
  const dir = String(path || '').split('/').slice(0, -1);
  let best = null;
  for (const f of files || []) {
    if (!/\.(csproj|fsproj|vbproj)$/i.test(f)) continue;
    const fd = f.split('/').slice(0, -1);
    if (fd.length <= dir.length && fd.every((p, i) => p === dir[i]) && (!best || fd.length > best.split('/').length - 1)) best = f;
  }
  return best;
}
