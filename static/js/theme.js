// SPDX-License-Identifier: AGPL-3.0-or-later
// Theme system — preset themes + custom color editing, stored in localStorage
// ES6 module

import Storage from './storage.js';
import uiModule from './ui.js';
import { initColorPickers, attachColorPicker } from './colorPicker.js';
import { hexToRgb } from './color/hex.js';
import { prefersReducedMotion, whenShut } from './motion.js';
import { makeWindowDraggable } from './windowDrag.js';
import { esc } from './util/escapeHtml.js';

export const THEMES = {
  // The Pantheon look (getpantheon.ai): near-black ink, cool steel lines and a
  // single warm gold accent. The default for anyone who hasn't picked a theme;
  // its light twin follows the system's light mode. Like every theme, both
  // open in the `hairline` finish (see `DEFAULT_FINISH`, `static/hairline.css`).
  pantheon:   { bg:'#06080e', fg:'#eaedf4', panel:'#0f1420', border:'#2a3142', red:'#f3b23f',
                advanced: { sendBtnBg: '#f3b23f', sendBtnHover: '#ffc96a',
                            userBubbleBg: '#151b2a', aiBubbleBg: '#06080e', bubbleBorder: '#1e2433',
                            inputBg: '#0f1420', inputBorder: '#2a3142', sidebarBg: '#0a0e17',
                            brandColor: '#f3b23f', brandMixTo: '#ffc96a', toggleActive: '#f3b23f' } },
  pantheonlight: { bg:'#f3f5f9', fg:'#0d1220', panel:'#ffffff', border:'#cfd4de', red:'#a05e00',
                advanced: { sendBtnBg: '#a05e00', sendBtnHover: '#8a5000',
                            userBubbleBg: '#eceff5', aiBubbleBg: '#f3f5f9', bubbleBorder: '#dde1e9',
                            inputBg: '#ffffff', inputBorder: '#cfd4de', sidebarBg: '#eceff5',
                            brandColor: '#d98a0b', brandMixTo: '#a05e00', toggleActive: '#a05e00' } },
  dark:       { bg:'#282c34', fg:'#9cdef2', panel:'#111111', border:'#355a66', red:'#e06c75' },
  light:      { bg:'#f0ebe3', fg:'#5a5248', panel:'#faf6f0', border:'#d4cdc2', red:'#c47d5a' },
  midnight:   { bg:'#0d1117', fg:'#c9d1d9', panel:'#161b22', border:'#30363d', red:'#f85149' },
  paper:      { bg:'#faf8f5', fg:'#3b3836', panel:'#ffffff', border:'#d5d0c8', red:'#c5ac4a' },
  // Spicy / fun themes
  // `B390` (`D-2026-10-26-01` §13): its surfaces a shade darker (ΔL −3.4), its red kept.
  forest:     { bg:'#1b2a1b', fg:'#a8d5a2', panel:'#142414', border:'#3d6b3d', red:'#7cb871' },
  ocean:      { bg:'#0b1a2c', fg:'#64d2ff', panel:'#091422', border:'#1e5074', red:'#4facfe' },
  ume:        { bg:'#2b1b2e', fg:'#f5c2e7', panel:'#1e1420', border:'#6c4675', red:'#f5a0c0' },
  copper:     { bg:'#1c1410', fg:'#e8c39e', panel:'#140f0a', border:'#7a5533', red:'#d4764e' },
  organs:     { bg:'#0a0406', fg:'#efe1c8', panel:'#15080a', border:'#3a1519', red:'#c83240' },
  lavender:   { bg:'#f3eef8', fg:'#3d3551', panel:'#faf7ff', border:'#cec3de', red:'#9b6dcc' },
  gpt:        { bg:'#212121', fg:'#ececec', panel:'#171717', border:'#424242', red:'#949494',
                advanced: { sendBtnBg: '#949494', sendBtnHover: '#7f7f7f',
                            userBubbleBg: '#2f2f2f', aiBubbleBg: '#171717',
                            inputBg: '#2f2f2f', brandColor: '#ffffff', brandMixTo: '#ffffff' } },
  claude:     { bg:'#262624', fg:'#f5f4f0', panel:'#30302e', border:'#4a4a47', red:'#c6613f' },
  // `B390`, the owner's call (`D-2026-10-26-01` §13): its pink, darkened to clear 4.5:1.
  cute:       { bg:'#fff0f5', fg:'#c9366b', panel:'#fff8fa', border:'#f0c0d0', red:'#ff6b9d' },
  // Familiar platform moods, drawn with Pantheon's own palette and tokens.
  guild:      { bg:'#202127', fg:'#e5e8f5', panel:'#292b35', border:'#484c60', red:'#a9b6ff' },
  codehost:   { bg:'#f1f5fb', fg:'#22344a', panel:'#f9fbff', border:'#a4b7cd', red:'#4a5fb2' },
  grove:      { bg:'#121b17', fg:'#e1ede4', panel:'#1c2921', border:'#405347', red:'#79d39d' },
  notebook:   { bg:'#f5f3ef', fg:'#292724', panel:'#fffefa', border:'#c6c1b9', red:'#80533f' },
  channel:    { bg:'#261a2b', fg:'#f4eaf4', panel:'#34243a', border:'#654c68', red:'#d8bb78' },
  video:      { bg:'#f5f6f8', fg:'#24262b', panel:'#ffffff', border:'#bfc5ce', red:'#ad2531' },
  mintchat:   { bg:'#f2faf5', fg:'#213b32', panel:'#ffffff', border:'#a6c5b5', red:'#226f55' },
};

const THEME_DESCRIPTIONS = {
  pantheon: 'Pantheon - the getpantheon.ai look: ink, steel and gold (the default)',
  pantheonlight: 'Pantheon light - the same look on paper white',
  guild: 'Guild — inspired by Discord chat spaces',
  codehost: 'Codehost — inspired by GitHub editor colours',
  grove: 'Grove — inspired by Spotify music greens',
  notebook: 'Notebook - inspired by Notion paper surfaces',
  channel: 'Channel - inspired by Slack aubergine spaces',
  video: 'Video - inspired by YouTube red on white',
  mintchat: 'Mintchat - inspired by WhatsApp chat greens',
};

// The preset a person sees before they pick one: the Pantheon look, light or
// dark after the operating system. `DEFAULT_THEME` is the dark one, for the
// places that need a single name (a script without `matchMedia`, the tests).
const DEFAULT_THEME = 'pantheon';
// What a preset's swatch reads; a name not listed reads as itself.
const THEME_LABELS = { pantheon: 'Pantheon', pantheonlight: 'Pantheon light', dark: 'original', gpt: 'GPT' };
const DEFAULT_LIGHT_THEME = 'pantheonlight';
export function defaultThemeName() {
  try {
    if (window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches) return DEFAULT_LIGHT_THEME;
  } catch (_) { /* no media queries: the dark one */ }
  return DEFAULT_THEME;
}
const LS_KEY = 'pantheon-theme';
const CUSTOM_THEMES_KEY = 'pantheon-custom-themes';

const FONT_MAP = {
  // The cockpit shell's face (`static/cockpit.css`), and the default since it
  // shipped. A theme saved under the old default stored no font, so it opens
  // in this one; a font a person chose is stored and kept.
  geist: "'Geist', system-ui, -apple-system, 'Segoe UI', sans-serif",
  mono: "'Fira Code', monospace",
  sans: "system-ui, -apple-system, 'Segoe UI', sans-serif",
  serif: "Georgia, 'Times New Roman', serif",
  opendyslexic: "'OpenDyslexic', sans-serif",
};
const DEFAULT_FONT = 'geist';
const DEFAULT_DENSITY = 'comfortable';
const MAX_CUSTOM_THEMES = 8;

// Default background patterns for built-in themes
const THEME_DEFAULT_PATTERN = {
  dark:       'none',
  light:      'dots',
  midnight:   'rain',
  paper:      'dots',
  forest:     'petals',
  ocean:      'constellations',
  organs:     'rain',
  ume:        'petals',
  cute:       'sparkles',
};

// Default effect colors for specific themes (overrides --fg)
const THEME_DEFAULT_EFFECT_COLOR = {
  midnight:   '#ffffff',
  organs:     '#451616',
  cute:       '#ff8cb8',
  ume:        '#f5a0c0',
};

// Default effect intensity (0..1) per theme. Any theme not listed defaults to 1.
const THEME_DEFAULT_INTENSITY = {
  midnight:   0.5,
  organs:     0.65,
};

// Default frosted-glass state per theme. Themes not listed default to false.
const THEME_DEFAULT_FROSTED = {
  lavender:   true,
};

// The finish: how the cockpit's surfaces are drawn, independent of the
// palette. `glass` is the cockpit as it shipped (translucent slabs, a light
// field, soft lift, gradient accents). `hairline` is the getpantheon.ai
// material: solid surfaces, one-pixel lines, small radii and flat gold accents
// (`static/hairline.css`). Every theme opens in hairline, each in its own
// colours (the owner, 2026-11-25: "Ensure all other themes follow suite,
// retaining the 'classy' new pantheon look"); glass stays one pick away in
// Customize -> Finish, and a finish a person picks is stored with the theme
// and wins.
export const FINISHES = ['glass', 'hairline'];
export const DEFAULT_FINISH = 'hairline';
export function defaultFinishFor(_name) {
  return DEFAULT_FINISH;
}

// ── Custom theme persistence ──
function _loadCustomThemes() {
  return Storage.getJSON(CUSTOM_THEMES_KEY, {});
}
function _saveCustomThemes(obj) {
  Storage.setJSON(CUSTOM_THEMES_KEY, obj);
}
export function saveCustomTheme(name, colors, opts) {
  const ct = _loadCustomThemes();
  // Enforce limit — allow overwriting existing, block new past max
  if (!ct[name] && Object.keys(ct).length >= MAX_CUSTOM_THEMES) {
    return 'limit';
  }
  const entry = { ...colors };
  if (opts) {
    if (opts.font) entry.font = opts.font;
    if (opts.density) entry.density = opts.density;
    if (opts.bgPattern) entry.bgPattern = opts.bgPattern;
    if (opts.bgEffectColor) entry.bgEffectColor = opts.bgEffectColor;
    if (opts.bgEffectIntensity !== undefined) entry.bgEffectIntensity = opts.bgEffectIntensity;
    if (opts.bgEffectSize !== undefined) entry.bgEffectSize = opts.bgEffectSize;
    if (opts.frosted !== undefined) entry.frosted = !!opts.frosted;
    if (opts.finish) entry.finish = opts.finish;
  }
  ct[name] = entry;
  _saveCustomThemes(ct);
  _syncCustomThemesToServer(ct);
  initThemeUI();
  return 'ok';
}
export function deleteCustomTheme(name) {
  const ct = _loadCustomThemes();
  delete ct[name];
  _saveCustomThemes(ct);
  _syncCustomThemesToServer(ct);
  initThemeUI();
}
function _syncCustomThemesToServer(ct) {
  try {
    fetch('/api/prefs/custom-themes', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      body: JSON.stringify({ value: ct }),
    }).catch(e => console.warn('Theme sync (custom) failed:', e));
  } catch (e) { console.warn('Theme sync (custom) error:', e); }
}

// --- Syntax color derivation from theme base colors ---
function hexToHSL(hex) {
  const rgb = hexToRgb(hex) || { r: 0, g: 0, b: 0 };
  const r = rgb.r / 255;
  const g = rgb.g / 255;
  const b = rgb.b / 255;
  const max = Math.max(r, g, b), min = Math.min(r, g, b);
  let h, s, l = (max + min) / 2;
  if (max === min) { h = s = 0; }
  else {
    const d = max - min;
    s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
    if (max === r) h = ((g - b) / d + (g < b ? 6 : 0)) / 6;
    else if (max === g) h = ((b - r) / d + 2) / 6;
    else h = ((r - g) / d + 4) / 6;
  }
  return [h * 360, s * 100, l * 100];
}

function hslToHex(h, s, l) {
  h = ((h % 360) + 360) % 360;
  s = Math.max(0, Math.min(100, s)) / 100;
  l = Math.max(0, Math.min(100, l)) / 100;
  const a = s * Math.min(l, 1 - l);
  const f = n => { const k = (n + h / 30) % 12; return l - a * Math.max(-1, Math.min(k - 3, 9 - k, 1)); };
  const toHex = v => Math.round(v * 255).toString(16).padStart(2, '0');
  return '#' + toHex(f(0)) + toHex(f(8)) + toHex(f(4));
}

function deriveSyntaxColors(colors) {
  return _syntaxClearsTheBlock(_syntaxAtFixedLightness(colors));
}

/**
 * `B2337`: the Code editor's own theme. The syntax variables (`--hl-*`) one of
 * `THEMES` sets, so the editor can wear it while the app wears another; and
 * the names it offers, with the labels the theme picker uses. Null for a name
 * that isn't one of `THEMES`.
 */
export function syntaxVarsFor(name) {
  const colors = Object.prototype.hasOwnProperty.call(THEMES, name) ? THEMES[name] : null;
  if (!colors) return null;
  const syn = deriveSyntaxColors(colors);
  const out = {};
  for (const k of ['bg', 'fg', 'keyword', 'string', 'comment', 'function', 'number', 'builtin', 'variable', 'params']) {
    if (typeof syn[k] === 'string') out[`--hl-${k}`] = syn[k];
  }
  return out;
}

export function themeChoices() {
  return Object.keys(THEMES).map((name) => [name, THEME_LABELS[name] || name.charAt(0).toUpperCase() + name.slice(1)]);
}

// The palette as the derivation picks it, one lightness per scheme; what
// `deriveSyntaxColors` hands on is this after `B1554`'s walk below.
function _syntaxAtFixedLightness(colors) {
  const [fgH, fgS, fgL] = hexToHSL(colors.fg);
  const [bgH, bgS, bgL] = hexToHSL(colors.bg);
  const [redH, redS, redL] = hexToHSL(colors.red || '#e06c75');
  const isDark = bgL < 50;
  const codeBgL = isDark ? Math.max(bgL - 4, 0) : Math.min(bgL + 4, 100);
  return {
    bg: hslToHex(bgH, bgS, codeBgL),
    fg: colors.fg,
    keyword: hslToHex((redH + 280) % 360, Math.min(redS + 10, 80), isDark ? 70 : 45),
    string: hslToHex(40, Math.min(fgS + 20, 70), isDark ? 72 : 42),
    comment: hslToHex(fgH, Math.max(fgS - 20, 5), isDark ? (fgL * 0.5 + bgL * 0.5) : (fgL * 0.5 + bgL * 0.5)),
    // `B395`: 42, not 45, on a light page. `--hl-function` is also `--link-fg`
    // (`B23`), and at 45 the three lightest backgrounds held it just under AA —
    // `light` 4.19, `lavender` 4.36, `cute` 4.38 against `--bg`, `notebook`
    // 4.47. 42 is the lightest step that clears every light palette's panel,
    // page and code block (worst `light` against `--bg`, 4.69); the dark arm is
    // unchanged. `static/index.html`'s first-paint copy says the same number.
    function: hslToHex(210, Math.min(fgS + 20, 75), isDark ? 70 : 42),
    // Extra token colors for richer highlighting
    number: hslToHex(20, Math.min(fgS + 15, 65), isDark ? 68 : 48),
    builtin: hslToHex(180, Math.min(fgS + 15, 60), isDark ? 65 : 40),
    variable: hslToHex((fgH + 30) % 360, Math.min(fgS + 5, 60), isDark ? fgL : fgL),
    params: hslToHex(fgH, Math.max(fgS - 5, 10), isDark ? Math.min(fgL + 8, 85) : Math.max(fgL - 8, 25)),
  };
}

//: `B1554`. **Every syntax colour clears 4.5:1 on the code block it is painted
//: on.** The fixed lightnesses above are one number per scheme for every
//: palette, so five of them landed under AA on `--hl-bg` somewhere — measured
//: over the 23: `comment` on 16, `number` 8, `string` 7, `builtin` 5,
//: `keyword` 3. Each is moved, per palette, the least that clears, toward
//: whichever of black or white is legible on the block (`onAccentFor`), so its
//: hue holds and a colour that already cleared is left exactly as it was —
//: `function` (`--link-fg`, `B395`) among them. Comments get no lower floor:
//: they are text a person reads. `static/index.html`'s first-paint copy does
//: the same walk, so the two writers agree on every palette.
function _syntaxClearsTheBlock(syn) {
  const ink = onAccentFor(syn.bg);
  for (const key of ['keyword', 'string', 'comment', 'function', 'number', 'builtin', 'variable', 'params']) {
    syn[key] = towardFloor(syn[key], [syn.bg], ink, 4.5);
  }
  return syn;
}

// `P1-08`. WCAG 2.x relative luminance, and the one foreground choice made
// from it. Kept here beside `applyColors` rather than in `color/hex.js`,
// because `.pantheon/check-contrast.py` audits the same formula over the same
// `THEMES` and the two have to be readable against each other (`Law 7`);
// `tests/test_the_button_clears_the_floor_js.py` runs this function and that
// script on every palette and fails if they disagree.
function _srgbChannel(v) {
  return v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
}

export function relativeLuminance(hex) {
  const rgb = hexToRgb(hex);
  if (!rgb) return 0;
  const [r, g, b] = [rgb.r, rgb.g, rgb.b].map((c) => _srgbChannel(c / 255));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

export function contrastRatio(a, b) {
  const la = relativeLuminance(a);
  const lb = relativeLuminance(b);
  const hi = Math.max(la, lb);
  const lo = Math.min(la, lb);
  return (hi + 0.05) / (lo + 0.05);
}

//: `B1404`. **A control's boundary, strengthened only as far as the floor
//: needs.** WCAG 1.4.11 asks 3:1 of a UI component boundary against its
//: background; measured over all 23 palettes, `--border` misses that against
//: `--panel` on **22** of them — `organs` at 1.21, `claude` 1.49, `light`
//: 1.47 — and the best, `cyberpunk`, reaches only 3.82.
//:
//: 1.4.11 asks nothing of a decorative edge, and 785 of the 961 `var(--border)`
//: sites are exactly that: panel edges, card outlines, dividers, table rules.
//: So this is a **second** token for the 176 that are control boundaries, not a
//: lifted `--border` for all of them — lifting one would flatten the difference
//: between a text field and a panel edge on every palette, which is what
//: `D-2026-08-26-03` protects the themes from (`D-2026-10-17-02` §3).
//:
//: Mixed **toward the theme's own `--fg`**, by the smallest amount that clears
//: the floor, so a palette keeps its border's character where it can afford to:
//: `cyberpunk` needs 0%, `copper` 4%, `forest` 10%, `ume` 14%. The two that
//: move a long way are `cute` (84%) and `retrowave` (68%), and that is `B15`
//: showing through — a palette whose border is 1.5:1 on its own panel has to
//: move a long way to become visible, and the alternative is a control nobody
//: can find.
//:
//: There is **no first-paint mirror** of this, deliberately, unlike `--accent`
//: and `--on-accent`. The stylesheet reads it as
//: `var(--border-control, var(--border))`, so before the module boots a control
//: paints with today's border — one frame of a *weaker* outline, which is the
//: appearance that shipped yesterday, not an illegible one. `--on-accent`
//: needed its mirrors because its fallback was white on a yellow button.
export function controlBorderFor(borderHex, panelHex, fgHex, floor = 3) {
  if (!panelHex) return borderHex;
  return towardFloor(borderHex, [panelHex], fgHex, floor);
}

// `#rgb` or `#rrggbb` as `{r, g, b}`; null for anything else.
function _rgb6(hex) {
  const h = String(hex || '').replace('#', '');
  const d = h.length === 3 ? h[0] + h[0] + h[1] + h[1] + h[2] + h[2] : h;
  return d.length === 6 ? hexToRgb('#' + d) : null;
}

//: `pct` percent of `towardHex` mixed into `hex`, in sRGB — what
//: `color-mix(in srgb, <toward> pct%, <hex>)` paints — as `#rrggbb`.
export function mixHex(hex, towardHex, pct) {
  const a = _rgb6(hex);
  const b = _rgb6(towardHex);
  if (!a || !b) return hex;
  const t = pct / 100;
  const ch = (x, y) => Math.round(y * t + x * (1 - t));
  return '#' + [ch(a.r, b.r), ch(a.g, b.g), ch(a.b, b.b)]
    .map((v) => Math.max(0, Math.min(255, v)).toString(16).padStart(2, '0')).join('');
}

//: `B1552`, `B1554` — `controlBorderFor`'s loop, lifted out so it is the one
//: way this module moves a colour to a floor (`Law 14`). `hex` mixed toward
//: `towardHex` one percent at a time from *nothing added*, until it clears
//: `floor` against EVERY colour in `grounds`: a palette whose colour already
//: clears keeps it exactly, and one that does not moves the least that clears
//: — the character of the palette is what is left alone. `towardHex` when
//: even all the way there is not enough; `hex` when it cannot be read.
export function towardFloor(hex, grounds, towardHex, floor) {
  if (!_rgb6(hex) || !_rgb6(towardHex)) return hex;
  const under = (grounds || []).filter(Boolean);
  // A hundred cheap comparisons per colour, once per theme switch.
  for (let pct = 0; pct <= 100; pct += 1) {
    const candidate = mixHex(hex, towardHex, pct);
    if (under.every((g) => contrastRatio(candidate, g) >= floor)) return candidate;
  }
  return towardHex;
}

//: Whichever of black or white is legible on `accentHex`. The endpoints of the
//: luminance range, so the winner is the best any foreground can do — and the
//: audit says the winner always clears 4.5:1 on every shipped palette.
export function onAccentFor(accentHex) {
  return contrastRatio('#000000', accentHex) >= contrastRatio('#ffffff', accentHex)
    ? '#000000'
    : '#ffffff';
}

// Advanced picker key → CSS variable mapping
const ADV_KEYS = [
  { key: 'userBubbleBg',       css: '--user-bubble-bg',    label: 'User Chat Bubble', group: 'Chat Bubbles' },
  { key: 'aiBubbleBg',         css: '--ai-bubble-bg',      label: 'AI Chat Bubble',   group: 'Chat Bubbles' },
  { key: 'bubbleBorder',       css: '--bubble-border',     label: 'Border Chat Bubble', group: 'Chat Bubbles' },
  { key: 'sidebarBg',          css: '--sidebar-bg',        label: 'Sidebar Bg',       group: 'Sidebar' },
  { key: 'brandColor',         css: '--brand-color',       label: 'Logo',    group: 'Sidebar' },
  { key: 'brandMixTo',         css: '--brand-mix-to',      label: 'Logo gradient end', group: 'Sidebar' },
  { key: 'hamburgerColor',     css: '--hamburger-color',   label: 'Hamburger Menu',   group: 'Sidebar' },
  { key: 'inputBg',            css: '--input-bg',          label: 'Input background',         group: 'Chat Input / Prompt Area' },
  { key: 'inputBorder',        css: '--input-border',      label: 'Input border',     group: 'Chat Input / Prompt Area' },
  { key: 'sendBtnBg',          css: '--send-btn-bg',       label: 'Send button',         group: 'Chat Input / Prompt Area' },
  { key: 'sendBtnHover',       css: '--send-btn-hover',    label: 'Send hover',       group: 'Chat Input / Prompt Area' },
  { key: 'codeBg',             css: '--code-bg',           label: 'Code background',          group: 'Code Blocks' },
  { key: 'codeFg',             css: '--code-fg',           label: 'Code text',        group: 'Code Blocks' },
  { key: 'toggleActive',       css: '--toggle-active',     label: 'Switch on',        group: 'Controls' },
];

function computeAdvancedDefaults(colors) {
  const syn = deriveSyntaxColors(colors);
  const red = colors.red || '#e06c75';
  return {
    userBubbleBg: colors.bg,
    aiBubbleBg: colors.panel,
    bubbleBorder: colors.border,
    sidebarBg: colors.panel,
    brandColor: red,
    brandMixTo: colors.fg,
    hamburgerColor: colors.fg,
    inputBg: colors.panel,
    inputBorder: colors.border,
    sendBtnBg: red,
    sendBtnHover: red,
    codeBg: syn.bg,
    codeFg: syn.fg,
    toggleActive: red,
  };
}

function generateHarmonyColors(accentHex, harmonyType, mode) {
  const [h, s] = hexToHSL(accentHex);
  const isDark = mode === 'dark';

  let bgH, bgS, bgL, fgS, fgL, panelL, borderH, borderS, borderL;

  if (harmonyType === 'complementary') {
    bgH = h; bgS = Math.max(s * 0.15, 3);
    bgL = isDark ? 13 : 95; fgL = isDark ? 85 : 15; fgS = Math.max(s * 0.2, 5);
    panelL = isDark ? 8 : 98;
    borderH = h; borderS = Math.max(s * 0.25, 8); borderL = isDark ? 28 : 75;
  } else if (harmonyType === 'analogous') {
    bgH = (h - 30 + 360) % 360; bgS = Math.max(s * 0.12, 3);
    bgL = isDark ? 14 : 95; fgL = isDark ? 84 : 18; fgS = Math.max(s * 0.15, 5);
    panelL = isDark ? 9 : 97;
    borderH = (h + 30) % 360; borderS = Math.max(s * 0.3, 10); borderL = isDark ? 30 : 72;
  } else if (harmonyType === 'triadic') {
    bgH = (h + 240) % 360; bgS = Math.max(s * 0.1, 2);
    bgL = isDark ? 13 : 96; fgL = isDark ? 86 : 14; fgS = Math.max(s * 0.18, 5);
    panelL = isDark ? 8 : 99;
    borderH = (h + 120) % 360; borderS = Math.max(s * 0.2, 8); borderL = isDark ? 28 : 74;
  } else { // monochromatic
    bgH = h; bgS = Math.max(s * 0.08, 2);
    bgL = isDark ? 12 : 96; fgL = isDark ? 87 : 13; fgS = Math.max(s * 0.15, 5);
    panelL = isDark ? 7 : 99;
    borderH = h; borderS = Math.max(s * 0.2, 6); borderL = isDark ? 26 : 76;
  }

  return {
    bg: hslToHex(bgH, bgS, bgL),
    fg: hslToHex(h, fgS, fgL),
    panel: hslToHex(bgH, bgS * 0.6, panelL),
    border: hslToHex(borderH, borderS, borderL),
    red: accentHex,
  };
}


// P3-09 — which colour scheme the browser should paint its own controls in.
//
// Native `<select>` popups, scrollbars, checkboxes and form controls are drawn
// by the browser, not by this stylesheet, and `color-scheme` is the only thing
// that tells it which way. Four rules hardcoded `dark`, so on the four light
// themes a light page opened a black dropdown. The fix existed and could not
// run: `:root.light select { color-scheme: light }` sits behind a class no
// code has ever added — light themes push values through the five tokens and
// never add a class (`P3-09`, and `:root.light` is unreachable at the fork
// point too).
//
// Derived from the background rather than from a theme name, so a custom
// palette gets the right answer without being listed anywhere. WCAG relative
// luminance, threshold 0.5: the four light themes measure 0.83–0.94 and the
// lightest of the twelve dark ones measures 0.025, so nothing is near the line.
//
// Mirrored in `static/index.html`'s first-paint script and in
// `static/login.html`, for the same reason `--accent` is — this module has not
// booted when those paint, and a scrollbar that flips colour after load is the
// flash they exist to prevent.
// `B2415`. The two sets in `style.css` (`:root` and `:root.light`), mirrored.
export const LABEL_INKS = {
  dark: { health: '#5fb3a3', legal: '#8f9bd6', financial: '#d1a54a',
          confidential: '#d9786b', 'trade-secret': '#c46bd1', custom: '#9aa5b1' },
  light: { health: '#1f7a6b', legal: '#4651a3', financial: '#8a6410',
           confidential: '#a8392b', 'trade-secret': '#8a2f96', custom: '#5b6670' },
};

function _isLightBackground(hex) {
  const d = String(hex || '').replace('#', '');
  if (d.length !== 6) return false;
  const lin = [0, 2, 4].map(function (i) {
    const c = parseInt(d.slice(i, i + 2), 16) / 255;
    return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
  });
  return (0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]) > 0.5;
}

export function applyColors(colors) {
  const s = document.documentElement.style;
  s.setProperty('color-scheme', _isLightBackground(colors.bg) ? 'light' : 'dark');
  // The cockpit's material follows the same test (`static/cockpit.css`).
  document.documentElement.setAttribute('data-ck-tone', _isLightBackground(colors.bg) ? 'light' : 'dark');
  s.setProperty('--bg', colors.bg);
  s.setProperty('--fg', colors.fg);
  s.setProperty('--panel', colors.panel);
  s.setProperty('--border', colors.border);
  if (colors.red) s.setProperty('--red', colors.red);
  // P1-01. Never in `:root`. The fallback in `var(--accent, var(--red))` fires
  // only while `--accent` is undefined, so a `:root` definition retires it at
  // all 555 of those sites in `style.css` at once and hands all sixteen themes
  // the same accent. Per theme instead, beside `--red` and guarded the same
  // way: `THEMES` carries no `accent` key and `generateHarmonyColors()` returns
  // none, so every accent is its own theme's red today. Those 555 keep the
  // colour they already had; the 200 bare `var(--accent)` sites, voided at
  // computed-value time for as long as nothing defined the token, resolve for
  // the first time. An `accent:` key parts a theme from its red.
  //
  // Mirrored in `static/index.html`'s first-paint script and in
  // `static/login.html` — the other two places `--red` is written. Neither is
  // reachable from here: index.html paints before this module boots, and
  // `initThemeUI()` returns at its missing `#themeGrid` on the login page,
  // above the `applyColors()` call below.
  //
  // Counts re-derived from `style.css` 2026-08-30 and they move as it grows;
  // `tests/test_accent_token_js.py` measures rather than trusts them.
  const _accent = colors.accent || colors.red;
  if (_accent) s.setProperty('--accent', _accent);

  // `P1-08` / `D-2026-09-08-01`. **The foreground that is legible on this
  // theme's accent, computed rather than assumed to be white.**
  //
  // `.send-btn` and 18 other rules hard-coded `color:#fff` on an accent
  // background. Re-measured 2026-10-17 with `.pantheon/check-contrast.py`
  // across all **23** palettes (the row said sixteen; seven have been added
  // since, which is why the audit reads `THEMES` instead of a count): white on
  // the accent clears WCAG 4.5:1 on **five** of them and misses on eighteen —
  // `terminal` at **1.37**, `grove` 1.81, `channel` 1.86, `guild` 1.94, `ume`
  // 1.97, `paper` 2.24, down the list.
  //
  // Picking whichever of black or white actually clears is not a compromise
  // between them; it is the maximum any foreground can reach on a given
  // background, so if this fails the floor no colour would have passed. The
  // measurement says it never fails: the worst case across every palette is
  // `claude` at **5.18**, and — the part that matters — it clears on `cute`
  // (**7.84**) and `retrowave` (**5.48**) too, the two themes `B15` records as
  // having no legible foreground against their own panel. A filled button with
  // a computed foreground is therefore the only one of the five designs
  // measured that reaches the floor on all 23, which is the answer to the
  // ruling's *"a different button design is the only fix available there"*.
  //
  // Black and white only. A derived mid-tone would have to be re-checked per
  // theme and could not be reasoned about from this file; these two are the
  // endpoints of the luminance range and one of them always wins.
  if (_accent) s.setProperty('--on-accent', onAccentFor(_accent));

  // `B1404`. The control-boundary border, 3:1 against this theme's own panel.
  // Only set when the palette gives us all three inputs; the stylesheet's
  // `var(--border-control, var(--border))` carries it otherwise, which is
  // today's appearance rather than a broken one.
  if (colors.border && colors.panel && colors.fg) {
    s.setProperty('--border-control',
                  controlBorderFor(colors.border, colors.panel, colors.fg));
  }

  // `B2415`. Sensitivity label colours per theme: the light set on a light
  // background and the dark set on a dark one, whatever `.light` says, so a
  // label chip and the banner keep their contrast on every palette.
  const _inks = _isLightBackground(colors.bg) ? LABEL_INKS.light : LABEL_INKS.dark;
  for (const [k, v] of Object.entries(_inks)) s.setProperty(`--label-${k}`, v);

  // Keep the mobile browser toolbar / status bar matched to the theme bg
  // (same as the early head-script does on first paint).
  const _mtc = document.querySelector('meta[name="theme-color"]');
  if (_mtc && colors.bg) _mtc.setAttribute('content', colors.bg);

  // Derive and apply syntax highlighting colors
  const syn = deriveSyntaxColors(colors);
  s.setProperty('--hl-bg', syn.bg);
  s.setProperty('--hl-fg', syn.fg);
  s.setProperty('--hl-keyword', syn.keyword);
  s.setProperty('--hl-string', syn.string);
  s.setProperty('--hl-comment', syn.comment);
  s.setProperty('--hl-function', syn.function);
  s.setProperty('--hl-number', syn.number);
  s.setProperty('--hl-builtin', syn.builtin);
  s.setProperty('--hl-variable', syn.variable);
  s.setProperty('--hl-params', syn.params);

  // Apply advanced overrides (or defaults). Unconditionally, every key, every
  // call — an override that is absent from `colors` has to be written back to
  // its default here or the previous theme's value stays on the element. That
  // is why the mirrors of this list in index.html and login.html may not carry
  // a key this one lacks: nothing else ever clears one.
  const adv = colors.advanced || {};
  const defaults = computeAdvancedDefaults(colors);
  for (const { key, css } of ADV_KEYS) {
    s.setProperty(css, adv[key] || defaults[key]);
  }

  // `B1552`. **The label of an on chip, legible on its own tint.** The
  // composer strip's on-state paints the theme's red on a 12% red tint, and
  // measured over all 23 palettes on the surfaces it sits on — the composer
  // (`--input-bg`), the composer in plan mode (8% accent over it), and the page
  // (`--bg`, `--panel`, under the Auto-approve badge, which wears the same
  // on-state) — that label missed 4.5:1 on twelve of them: `paper` 1.95,
  // `cute` 2.14, `light` 2.47, `claude` 2.66 … `cyberpunk` 4.49. So it moves,
  // per palette, the least that clears: toward whichever of black or white is
  // legible on the composer (`onAccentFor`), which keeps its hue. The rest
  // clear already and keep their red exactly; the tint stays the red. The
  // 0.02 is rounding: these grounds are rounded to a hex here, and the browser
  // composites the tint itself. No first-paint mirror, as for
  // `--border-control`: no chip is on before this module boots, and the
  // fallback is today's red.
  const _red = colors.red || '#e06c75';
  const _inputBg = adv.inputBg || defaults.inputBg;
  const _planBar = mixHex(_inputBg, _accent || _red, 8);
  const _onTint = [_inputBg, _planBar, colors.bg, colors.panel]
    .filter(Boolean).map((under) => mixHex(under, _red, 12));
  s.setProperty('--chip-on-fg', towardFloor(_red, _onTint, onAccentFor(_inputBg), 4.5 + 0.02));
  // `B1557`. **The label of an off chip, legible too.** An off chip was drawn
  // as `--fg` at `opacity: 0.5`, and half the text colour over the composer
  // measured under 4.5:1 on all 23 palettes (`retrowave` 1.96, `cute` 2.14,
  // `light` 2.29 … `organs` 4.36). Off is a state of an operable switch, not
  // a disabled control, so its label has to read. It starts from exactly what
  // was painted — `--fg` half-way over the composer — and moves toward `--fg`
  // the least that clears 4.5:1 on the composer, the composer in plan mode,
  // and the hover tint (8% accent) over each, so it stays as quiet as a label
  // that reads can be and quieter than the on-state. `--fg` clears on
  // `--panel` on every shipped palette (`check-contrast.py` A), and `--panel`
  // is the default `--input-bg`; a custom composer colour that `--fg` does
  // not clear moves toward black or white instead (`onAccentFor`).
  if (colors.fg) {
    const _offGrounds = [_inputBg, _planBar].flatMap((g) => [g, mixHex(g, _accent || _red, 8)]);
    const _offToward = _offGrounds.every((g) => contrastRatio(colors.fg, g) >= 4.5 + 0.02)
      ? colors.fg : onAccentFor(_inputBg);
    s.setProperty('--chip-off-fg',
                  towardFloor(mixHex(_inputBg, colors.fg, 50), _offGrounds, _offToward, 4.5 + 0.02));
  }

  // Update favicon to match theme accent color. `_accent`, not `colors.red`:
  // the comment said accent and the argument said red, and until P1-01 made
  // the accent separately settable those were the same value for every theme.
  // A theme carrying its own `accent` would otherwise get an accent-coloured
  // UI and a red mark (it was upstream's red boat then; P0-13 replaced it).
  _updateFavicon(_accent || '#e06c75');
}

// Pantheon's mark (P0-13): the portico and dome of docs/brand/pantheon-mark.svg,
// drawn by scripts/branding/make_marks.py. It replaced upstream's sailing boat,
// which the licence allowed and P0-13 ruled out as upstream's identity. The
// same path is inline in index.html (the <link rel="icon"> and the first-paint
// script) and login.html, which run before this module; the test
// tests/test_pantheon_has_its_own_mark.py holds all of them to the SVG.
const _PANTHEON_MARK_D = 'M5.18 12A11 11 0 0 1 26.82 12L25.74 12L16 7.82L6.26 12ZM16 10L30 16L2 16ZM4 18L28 18L28 20L4 20ZM5 20L8 20L8 26L5 26ZM11.33 20L14.33 20L14.33 26L11.33 26ZM17.67 20L20.67 20L20.67 26L17.67 26ZM24 20L27 20L27 26L24 26ZM2 26L30 26L30 28L2 28Z';

// Per-route SVG shape registry — kept in sync with the inline favicon
// script in index.html so a theme change keeps the route icon, not the
// mark. Returns the inner SVG markup colored with `fg`. P0-13: these are
// docs/brand/routes/*.svg (solid, the detail cut out, even-odd), not
// upstream's outline shapes.
const _ROUTE_FAVICON_SHAPES = {
  '/calendar':
    "<path fill='__C__' fill-rule='evenodd' d='M9 3L12 3L12 7L9 7ZM20 3L23 3L23 7L20 7ZM4 7L28 7L28 12L4 12ZM4 14L28 14L28 28L4 28ZM17 18L23 18L23 24L17 24Z'/>",
  '/notes':
    "<path fill='__C__' fill-rule='evenodd' d='M7 4L19 4L25 10L25 28L7 28ZM11 13L21 13L21 15L11 15ZM11 18L21 18L21 20L11 20ZM11 23L17 23L17 25L11 25Z'/>",
  '/cookbook':
    "<path fill='__C__' fill-rule='evenodd' d='M2 9L9 8L29 8L29 13L24 13L21 17L21 21L26 22L27 27L9 27L10 22L15 21L15 17L12 13L9 13Z'/>",
  '/email':
    "<path fill='__C__' fill-rule='evenodd' d='M4 8L28 8L28 25L4 25ZM6 10L16 17L26 10L26 12.5L16 19.5L6 12.5Z'/>",
  '/memory':
    "<path fill='__C__' fill-rule='evenodd' d='M14 4.5A5.46 5.46 0 0 0 5.87 7.87A5.46 5.46 0 0 0 2.5 16A5.46 5.46 0 0 0 5.87 24.13A5.46 5.46 0 0 0 14 27.5ZM16 4.5A5.46 5.46 0 0 1 24.13 7.87A5.46 5.46 0 0 1 27.5 16A5.46 5.46 0 0 1 24.13 24.13A5.46 5.46 0 0 1 16 27.5Z'/>",
  '/gallery':
    "<path fill='__C__' fill-rule='evenodd' d='M4 6L28 6L28 26L4 26ZM7 23L13 15L17 20L20 17L25 23ZM14 11A2.5 2.5 0 0 1 9 11A2.5 2.5 0 0 1 14 11Z'/>",
  '/tasks':
    "<path fill='__C__' fill-rule='evenodd' d='M8 4L24 4A4 4 0 0 1 28 8L28 24A4 4 0 0 1 24 28L8 28A4 4 0 0 1 4 24L4 8A4 4 0 0 1 8 4ZM8.5 16.5L11 14L14 17L21.5 9.5L24 12L14 22Z'/>",
  '/library':
    "<path fill='__C__' fill-rule='evenodd' d='M4 22L28 22L28 28L4 28ZM23 24L25 24L25 26L23 26ZM7 15L25 15L25 20L7 20ZM20 17L22 17L22 18L20 18ZM5 8L23 8L23 13L5 13ZM18 10L20 10L20 11L18 11Z'/>",
};

function _updateFavicon(fg) {
  const path = (window.location.pathname || '').toLowerCase();
  const routeShape = _ROUTE_FAVICON_SHAPES[path];
  let svg;
  if (routeShape) {
    svg = `<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'>${routeShape.split('__C__').join(fg)}</svg>`;
  } else {
    svg = `<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'><path fill='${fg}' fill-rule='evenodd' d='${_PANTHEON_MARK_D}'/></svg>`;
  }
  const href = 'data:image/svg+xml,' + encodeURIComponent(svg);
  let link = document.querySelector("link[rel='icon']");
  if (!link) {
    link = document.createElement('link');
    link.rel = 'icon';
    link.type = 'image/svg+xml';
    document.head.appendChild(link);
  }
  link.href = href;
  let apple = document.querySelector("link[rel='apple-touch-icon']");
  if (!apple) {
    apple = document.createElement('link');
    apple.rel = 'apple-touch-icon';
    document.head.appendChild(apple);
  }
  apple.href = href;
}

// Cache of discovered custom fonts: { "Family Name": [ {file, url, format} ] }
let _customFonts = {};
// Track which custom font families already have @font-face injected
const _injectedFonts = new Set();

function _injectFontFace(familyName, variants) {
  if (_injectedFonts.has(familyName)) return;
  const style = document.createElement('style');
  style.dataset.customFont = familyName;
  const fmtMap = { woff2: 'woff2', woff: 'woff', ttf: 'truetype', otf: 'opentype' };
  for (const v of variants) {
    style.textContent += `@font-face { font-family: '${familyName}'; src: url('${v.url}') format('${fmtMap[v.format] || v.format}'); font-display: swap; }\n`;
  }
  document.head.appendChild(style);
  _injectedFonts.add(familyName);
}

// Fill the Font menu with the server's custom fonts, then restore `keepValue`.
// `P2-24`: it also hands the upload picker the server's allowlist (`accepted`),
// so the four suffixes it offers are the four the route takes — one list.
export function loadCustomFonts(select, keepValue) {
  return fetch('/api/fonts/custom', { credentials: 'same-origin' })
    .then(r => r.json())
    .then(data => {
      _customFonts = data.fonts || {};
      select.querySelectorAll('option[data-custom-font]').forEach(o => o.remove());
      for (const fam of Object.keys(_customFonts)) {
        const opt = document.createElement('option');
        opt.value = fam;
        opt.textContent = fam;
        opt.dataset.customFont = '1';
        select.appendChild(opt);
      }
      // Restore the chosen value after the options are populated
      select.value = keepValue;
      const input = document.getElementById('theme-font-upload-input');
      if (input && Array.isArray(data.accepted)) input.accept = data.accepted.join(',');
      _renderFontList(_customFonts);
      return data;
    })
    .catch(e => { console.warn('Custom fonts fetch failed:', e); return null; });
}

// `P2-24`. "Add a font": post the file, put its family in the Font menu and
// switch to it through the menu's own change handler, which applies and saves
// it exactly as picking it by hand does. What the server refused, it says why.
export async function addCustomFont(file) {
  const status = document.getElementById('theme-font-upload-status');
  const say = (msg) => { if (status) status.textContent = msg; };
  say(`Adding ${file.name}…`);
  const body = new FormData();
  body.append('file', file);
  let res;
  let data = {};
  try {
    res = await fetch('/api/fonts/custom', { method: 'POST', credentials: 'same-origin', body });
    data = await res.json().catch(() => ({}));
  } catch (e) {
    say("Couldn't reach the server.");
    return null;
  }
  if (!res.ok) {
    if (res.status === 403) say('Only an admin can add fonts.');
    else say(typeof data.detail === 'string' ? data.detail : "Couldn't add that font.");
    return null;
  }
  const select = document.getElementById('theme-font-select');
  if (select) {
    await loadCustomFonts(select, data.family);
    select.value = data.family;
    select.dispatchEvent(new Event('change'));
  }
  say(`Added ${data.family}.`);
  return data;
}

// `B937`. The custom fonts, listed under "Add a font" with where each came
// from. A font added by mistake could only be removed by deleting its file on
// the server; an uploaded family now has a Remove button, and one dropped into
// `static/fonts/custom/` says that is where it lives, because that file is the
// operator's and no route touches it. Built from text nodes: the names come
// from file names.
function _renderFontList(fonts) {
  const list = document.getElementById('theme-font-list');
  if (!list) return;
  list.replaceChildren();
  for (const [family, variants] of Object.entries(fonts || {})) {
    const uploaded = (variants || []).filter((v) => v.source === 'upload');
    const row = document.createElement('li');
    row.className = 'theme-font-row';
    const name = document.createElement('span');
    name.className = 'theme-font-name';
    name.textContent = family;
    row.appendChild(name);
    if (uploaded.length) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'theme-io-btn theme-font-remove';
      btn.textContent = 'Remove';
      btn.setAttribute('aria-label', `Remove ${family}`);
      btn.addEventListener('click', () => { removeCustomFont(family, uploaded); });
      row.appendChild(btn);
    } else {
      const where = document.createElement('span');
      where.className = 'theme-fd-label';
      where.textContent = 'On the server';
      where.title = 'In static/fonts/custom/ on the server. Delete the file there to remove it.';
      row.appendChild(where);
    }
    list.appendChild(row);
  }
  list.hidden = !list.children.length;
}

// `B937`. Remove an uploaded family, after asking: it goes for everyone on the
// server. If it was the font in use, the menu falls back to the default
// through its own change handler, which applies and saves it like a pick.
export async function removeCustomFont(family, files) {
  const status = document.getElementById('theme-font-upload-status');
  const say = (msg) => { if (status) status.textContent = msg; };
  const confirmed = uiModule && uiModule.styledConfirm
    ? await uiModule.styledConfirm(
      `Remove the font "${family}"? It goes from the Font menu for everyone on this server.`,
      { title: 'Remove font', confirmText: 'Remove', danger: true })
    : false;
  if (!confirmed) return null;
  for (const f of files || []) {
    let res;
    try {
      res = await fetch('/api/fonts/custom/' + encodeURIComponent(f.file),
        { method: 'DELETE', credentials: 'same-origin' });
    } catch (e) {
      say("Couldn't reach the server.");
      return null;
    }
    if (!res.ok) {
      say(res.status === 403 ? 'Only an admin can remove fonts.' : "Couldn't remove that font.");
      return null;
    }
  }
  document.querySelectorAll('style[data-custom-font]').forEach((st) => {
    if (st.dataset.customFont === family) st.remove();
  });
  _injectedFonts.delete(family);
  const select = document.getElementById('theme-font-select');
  if (select) {
    const wasChosen = select.value === family;
    await loadCustomFonts(select, select.value);
    // A hand-dropped file of the same family keeps it in the menu.
    if (wasChosen && !_customFonts[family]) {
      select.value = DEFAULT_FONT;
      select.dispatchEvent(new Event('change'));
    }
  }
  say(`Removed ${family}.`);
  return family;
}

function wireFontUpload() {
  const btn = document.getElementById('theme-font-upload-btn');
  const input = document.getElementById('theme-font-upload-input');
  if (!btn || !input || btn.dataset.wired) return;
  btn.dataset.wired = '1';
  btn.addEventListener('click', () => input.click());
  input.addEventListener('change', () => {
    const file = input.files && input.files[0];
    if (!file) return;
    addCustomFont(file).finally(() => { input.value = ''; });
  });
}

export function applyFontDensity(font, density) {
  const f = font || DEFAULT_FONT;
  const d = density || DEFAULT_DENSITY;
  let family = FONT_MAP[f];
  if (!family && _customFonts[f]) {
    // It's a custom font from the local folder
    _injectFontFace(f, _customFonts[f]);
    family = "'" + f + "', sans-serif";
  }
  if (!family) family = FONT_MAP[DEFAULT_FONT];
  document.documentElement.style.setProperty('--font-family', family);
  document.documentElement.classList.remove('density-compact', 'density-spacious');
  if (d !== 'comfortable') document.documentElement.classList.add('density-' + d);
}

// `B2519`. The face replies are read in and the face code is set in, kept in
// this browser as Text size is. Each is a class on <html> that cockpit.css
// turns into `--ck-font-reply` / `--ck-font-mono`; the defaults add none.
const REPLY_FONT_KEY = 'pantheon-reply-font';
const CODE_FONT_KEY = 'pantheon-code-font';
const REPLY_FONTS = ['app', 'inter', 'reading'];
const CODE_FONTS = ['geist-mono', 'fira', 'system'];

export function applyReplyFont(font) {
  const v = REPLY_FONTS.includes(font) ? font : 'app';
  document.documentElement.classList.toggle('reply-font-inter', v === 'inter');
  document.documentElement.classList.toggle('reply-font-reading', v === 'reading');
  return v;
}

export function applyCodeFont(font) {
  const v = CODE_FONTS.includes(font) ? font : 'geist-mono';
  document.documentElement.classList.toggle('code-font-fira', v === 'fira');
  document.documentElement.classList.toggle('code-font-system', v === 'system');
  return v;
}

function _wireStoredSelect(id, key, apply, fallback) {
  const el = document.getElementById(id);
  let stored = fallback;
  try { stored = localStorage.getItem(key) || fallback; } catch (e) {}
  const value = apply(stored);
  if (!el) return;
  const fresh = el.cloneNode(true); el.parentNode.replaceChild(fresh, el);
  fresh.value = value;
  fresh.addEventListener('change', () => {
    const v = apply(fresh.value);
    try { localStorage.setItem(key, v); } catch (e) {}
  });
}

// UI text-size scale (accessibility). Global and independent of the active
// theme, so the chosen size persists across theme switches. Stored as a plain
// percentage string ('100' | '110' | '125' | '150').
const UI_SCALE_KEY = 'pantheon-ui-scale';
const DEFAULT_UI_SCALE = '100';

export function applyUiScale(scale) {
  const s = scale || DEFAULT_UI_SCALE;
  // Only one non-default scale ('125'). Remove any legacy classes too so an
  // older stored value can't leave a stale zoom applied.
  document.documentElement.classList.remove('ui-scale-110', 'ui-scale-125', 'ui-scale-140');
  if (s === '125') document.documentElement.classList.add('ui-scale-125');
}

const _BG_CLASSES = ['bg-pattern-dots',
  'bg-pattern-synapse', 'bg-pattern-rain', 'bg-pattern-constellations',
  'bg-pattern-perlin-flow',
  'bg-pattern-petals', 'bg-pattern-sparkles', 'bg-pattern-embers',
  'bg-pattern-ascii'];   // `P9-16`, the ninth
const _CANVAS_PATTERNS = { synapse: _initSynapse, rain: _initRain, constellations: _initConstellations,
  'perlin-flow': _initPerlinFlow,
  petals: _initPetals, sparkles: _initSparkles, embers: _initEmbers,
  ascii: _initAscii };

// `P9-16`. The canvas patterns that are art and not only motion: under reduced
// motion they draw one still frame instead of starting nothing, because
// stopping the animation must not hide the art. The seven before it are motion
// through and through — a still frame of rain is an empty screen with streaks.
const _STILL_FRAME_PATTERNS = new Set(['ascii']);

// The still frame's redraw, while one is up: a still canvas does not repaint
// itself, so a colour or size change from the editor asks it to.
let _bgStillRedraw = null;

// `P9-16`. Which theme is showing, for the art that depends on it. Set where a
// theme is chosen (a swatch, the saved theme at start, an import).
let _bgThemeName = '';
function _noteBgTheme(name) { _bgThemeName = String(name || ''); }

export function applyBgEffectColor(color) {
  document.documentElement.style.setProperty('--bg-effect-color', color || '');
  if (_bgStillRedraw) _bgStillRedraw();
}

export function applyBgEffectIntensity(v) {
  // v is 0..1. Default 1 (full intensity) when missing.
  const n = (v === undefined || v === null || isNaN(v)) ? 1 : Math.max(0, Math.min(1, Number(v)));
  document.documentElement.style.setProperty('--bg-effect-intensity', String(n));
}

export function applyBgEffectSize(v) {
  // v is a multiplier 0.3..2.5. Default 1 when missing.
  const n = (v === undefined || v === null || isNaN(v)) ? 1 : Math.max(0.2, Math.min(3, Number(v)));
  document.documentElement.style.setProperty('--bg-effect-size', String(n));
  if (_bgStillRedraw) _bgStillRedraw();
}

/** Toggle the global "frosted glass" look — applies a translucent + blurred
 *  treatment to every panel, sidebar, modal, dropdown, and popover via CSS
 *  rules scoped to `body.theme-frosted`. */
export function applyFrostedGlass(on) {
  document.body.classList.toggle('theme-frosted', !!on);
}

/** The finish (`glass` | `hairline`), as `data-ck-finish` on <html> — the
 *  attribute `static/hairline.css` is scoped to. Anything unknown is the default. */
export function applyFinish(finish) {
  const f = FINISHES.includes(finish) ? finish : DEFAULT_FINISH;
  document.documentElement.setAttribute('data-ck-finish', f);
  return f;
}

/** The finish a saved theme opens in: the one stored with it, else its own default. */
export function savedFinish(saved) {
  if (saved && FINISHES.includes(saved.finish)) return saved.finish;
  return defaultFinishFor(saved ? saved.name : defaultThemeName());
}

// Read current size multiplier for JS effects (canvas-based).
function _getEffectSize() {
  const v = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--bg-effect-size'));
  return isNaN(v) ? 1 : v;
}

// Patterns where the intensity/size sliders have no visible effect.
const _STATIC_PATTERNS = new Set(['none', 'dots']);

export function applyBgPattern(pattern) {
  const p = pattern || 'none';
  document.body.classList.remove(..._BG_CLASSES);
  // Clean up any canvas backgrounds
  _bgStillRedraw = null;
  document.querySelectorAll('#synapse-canvas, #rain-canvas, #constellations-canvas, #perlin-flow-canvas, #petals-canvas, #sparkles-canvas, #embers-canvas, #ascii-canvas').forEach(c => c.remove());
  if (p !== 'none') document.body.classList.add('bg-pattern-' + p);
  // P1-12. Seven full-screen canvas animators hang off this one line, and a
  // `requestAnimationFrame` loop is invisible to the stylesheet guard — it is
  // painting pixels, not running a keyframe. The theme class is still applied,
  // so whatever static styling the pattern has is kept; only the motion stops.
  // D-2026-08-26-03 keeps the animated backgrounds; nobody asked for them to
  // keep running for a person whose operating system says otherwise.
  const reduced = prefersReducedMotion();
  // `P9-16`: art that keeps a still frame is drawn still, not hidden.
  const still = reduced && _STILL_FRAME_PATTERNS.has(p);
  if (_CANVAS_PATTERNS[p] && (!reduced || still)) {
    try {
      _CANVAS_PATTERNS[p]({ still });
    } catch (err) {
      // `P3-19`. The animator is decoration; the theme is not. Whatever it hit,
      // the `bg-pattern-*` class is already on the body, so the pattern falls
      // back to its static styling and everything after this line still runs.
      // Not swallowed (`P3-17`) — and any half-built canvas goes with it, so a
      // failed animator leaves nothing covering the page.
      // eslint-disable-next-line no-console
      console.warn(`Background pattern "${p}" could not start; using its static form.`, err);
      const orphan = document.getElementById(p + '-canvas');
      if (orphan) orphan.remove();
    }
  }
  // Hide sliders that do nothing on static patterns — or, under reduced
  // motion, on a canvas pattern that is not running to be adjusted. The note
  // says which of the two it is, because a control that vanishes with no
  // explanation reads as a bug.
  const hide = _STATIC_PATTERNS.has(p) || (reduced && !!_CANVAS_PATTERNS[p] && !still);
  const ig = document.getElementById('theme-bg-intensity-group');
  const sg = document.getElementById('theme-bg-size-group');
  if (ig) ig.style.display = hide ? 'none' : '';
  if (sg) sg.style.display = hide ? 'none' : '';
  const note = document.getElementById('theme-reduced-motion-note');
  if (note) note.hidden = !(reduced && !!_CANVAS_PATTERNS[p]);
}

// The cockpit (2026-10-30). Three presets were neon by design — pure green
// text on black, hot-pink text, cyan text under magenta — and there is no way
// to port them to a tasteful material without making them a different theme,
// so they were retired on the owner's instruction. Whoever had one saved
// lands on Dark, once, and the choice is written back.
export const RETIRED_THEMES = new Set(['terminal', 'retrowave', 'cyberpunk']);

export function getSaved() {
  let obj = Storage.getJSON(LS_KEY, null);
  if (obj && RETIRED_THEMES.has(obj.name)) {
    obj = { ...obj, name: 'dark', colors: THEMES.dark };
    delete obj.bgPattern; delete obj.bgEffectIntensity;
    Storage.setJSON(LS_KEY, obj);
  }
  // Migration: 'chatgpt' preset was renamed to 'gpt'
  if (obj && obj.name === 'chatgpt') obj.name = 'gpt';
  // Migration: 'sakura' preset was renamed to 'ume'
  if (obj && obj.name === 'sakura') obj.name = 'ume';
  return obj;
}

export function save(name, colors, opts) {
  _noteBgTheme(name);   // `P9-16`: the theme now showing, for the art that follows it
  const obj = { name, colors };
  if (opts) {
    if (opts.font && opts.font !== DEFAULT_FONT) obj.font = opts.font;
    if (opts.density && opts.density !== DEFAULT_DENSITY) obj.density = opts.density;
    if (opts.bgPattern && opts.bgPattern !== 'none') obj.bgPattern = opts.bgPattern;
    if (opts.bgEffectColor) obj.bgEffectColor = opts.bgEffectColor;
    if (opts.bgEffectIntensity !== undefined && opts.bgEffectIntensity !== 1) obj.bgEffectIntensity = opts.bgEffectIntensity;
    if (opts.bgEffectSize !== undefined && opts.bgEffectSize !== 1) obj.bgEffectSize = opts.bgEffectSize;
    if (opts.frosted) obj.frosted = true;
    if (opts.finish) obj.finish = opts.finish;
  }
  Storage.setJSON(LS_KEY, obj);
  _syncToServer(obj);
}

function _syncToServer(obj) {
  try {
    fetch('/api/prefs/theme', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      body: JSON.stringify({ value: obj }),
    }).catch(e => console.warn('Theme sync failed:', e));
  } catch (e) { console.warn('Theme sync error:', e); }
}

async function _loadFromServer() {
  try {
    const res = await fetch('/api/prefs/theme', { credentials: 'same-origin' });
    const data = await res.json();
    return data.value || null;
  } catch { return null; }
}


function syncPickers(colors) {
  document.getElementById('clr-bg').value = colors.bg;
  document.getElementById('clr-fg').value = colors.fg;
  document.getElementById('clr-panel').value = colors.panel;
  document.getElementById('clr-border').value = colors.border;
  document.getElementById('clr-red').value = colors.red;
  syncAdvancedPickers(colors);
}


function syncAdvancedPickers(colors) {
  const adv = colors.advanced || {};
  const defaults = computeAdvancedDefaults(colors);
  for (const { key } of ADV_KEYS) {
    const el = document.getElementById('adv-' + key);
    if (el) el.value = adv[key] || defaults[key];
  }
}

export function initThemeUI() {
  const themePopup = document.getElementById('theme-popup');
  const themeHeader = document.getElementById('theme-popup-header');
  if (themePopup && themeHeader && !themePopup.dataset.dragWired) {
    themePopup.dataset.dragWired = '1';
    makeDraggable(themePopup, themeHeader);
  }

  // Attach the in-house color picker to every color input in the theme panel.
  // Safe to call repeatedly — the picker marks inputs it's already wrapped.
  try { initColorPickers(document); } catch (e) { console.warn('Color picker init failed', e); }

  // Populate the advanced color inputs with their computed defaults right now.
  // BUG FIX: without this, untouched inputs sat at the browser-default `#000000`
  // until the user clicked a swatch; the first edit of ANY advanced input then
  // tripped readAdvanced() into storing every other `#000000` as an override —
  // e.g. editing Chat Bubble Border turned Sidebar Bg pure black.
  try {
    const saved = getSaved();
    if (saved && saved.colors) {
      syncAdvancedPickers(saved.colors);
    }
  } catch (e) { console.warn('syncAdvancedPickers on init failed', e); }
  // Wire up theme tabs (Themes / Customize)
  const themeTabs = document.getElementById('theme-tabs');
  if (themeTabs) {
    themeTabs.addEventListener('click', (e) => {
      const tab = e.target.closest('.admin-tab');
      if (!tab) return;
      const targetId = tab.dataset.tab;
      themeTabs.querySelectorAll('.admin-tab').forEach(t => t.classList.remove('active'));
      tab.classList.add('active');
      document.querySelectorAll('.theme-tab-panel').forEach(p => p.style.display = 'none');
      const panel = document.getElementById(targetId);
      if (panel) panel.style.display = '';
      // Show the opacity slider only on the Customize tab.
      const opWrap = document.getElementById('theme-opacity-wrap');
      if (opWrap) opWrap.classList.toggle('hidden', targetId !== 'theme-tab-customize');
      // Restore full opacity / blur on every other tab. The slider's effect
      // is meant to be Customize-only — peeking at the page while tweaking
      // colors — so swapping back to Themes (or Schedule) should look
      // exactly like the rest of the app's modals again.
      const popup = document.getElementById('theme-popup');
      if (popup) {
        if (targetId === 'theme-tab-customize') {
          // Reapply the Peek toggle's current state.
          if (opWrap && opWrap._apply) opWrap._apply();
        } else {
          popup.style.removeProperty('opacity');
          popup.style.removeProperty('background');
          popup.style.removeProperty('backdrop-filter');
          popup.style.removeProperty('-webkit-backdrop-filter');
          popup.querySelectorAll('.admin-card').forEach(c => {
            c.style.removeProperty('background');
            c.style.removeProperty('backdrop-filter');
            c.style.removeProperty('-webkit-backdrop-filter');
          });
        }
      }
    });
  }


  // Wire the "Peek" opacity toggle — fades the theme modal so the user can
  // see the page behind it while tweaking colors on the Customize tab.
  // On/off only (no slider); starts off, lives in the title bar, and is
  // cleared when the user swaps to Themes / Schedule.
  (function _wireOpacityToggle() {
    const toggle = document.getElementById('theme-opacity-wrap');
    const popup = document.getElementById('theme-popup');
    if (!toggle || !popup || toggle.dataset.bound === '1') return;
    toggle.dataset.bound = '1';
    const PEEK = 55; // % opacity when peeking
    const apply = (on) => {
      const cards = popup.querySelectorAll('.admin-card');
      if (on) {
        // Fade the modal + each inner card via color-mix — never element
        // opacity, so text, controls and swatches stay sharp.
        const bgMix    = `color-mix(in srgb, var(--bg)    ${PEEK}%, transparent)`;
        const panelMix = `color-mix(in srgb, var(--panel) ${PEEK}%, transparent)`;
        popup.style.setProperty('background', bgMix, 'important');
        popup.style.setProperty('backdrop-filter', 'none', 'important');
        popup.style.setProperty('-webkit-backdrop-filter', 'none', 'important');
        popup.style.removeProperty('opacity');
        cards.forEach(c => {
          c.style.setProperty('background', panelMix, 'important');
          c.style.setProperty('backdrop-filter', 'none', 'important');
          c.style.setProperty('-webkit-backdrop-filter', 'none', 'important');
        });
      } else {
        popup.style.removeProperty('opacity');
        popup.style.removeProperty('background');
        popup.style.removeProperty('backdrop-filter');
        popup.style.removeProperty('-webkit-backdrop-filter');
        cards.forEach(c => {
          c.style.removeProperty('background');
          c.style.removeProperty('backdrop-filter');
          c.style.removeProperty('-webkit-backdrop-filter');
        });
      }
    };
    // Expose so the tab-switch handler can reapply when returning to Customize.
    toggle._apply = () => apply(toggle.classList.contains('active'));
    toggle.addEventListener('click', () => {
      const on = !toggle.classList.contains('active');
      toggle.classList.toggle('active', on);
      toggle.setAttribute('aria-pressed', on ? 'true' : 'false');
      apply(on);
    });
  })();

  const grid = document.getElementById('themeGrid');
  if (!grid) return;

  const saved = getSaved();
  const activeName = saved ? saved.name : defaultThemeName();
  const customThemes = _loadCustomThemes();

  // Render preset swatches
  grid.innerHTML = Object.entries(THEMES).map(([name, c]) => `
    <div class="theme-swatch${name === activeName ? ' active' : ''}" data-theme="${name}" role="button" tabindex="0" aria-label="Use ${name} theme" title="${THEME_DESCRIPTIONS[name] || name}">
      <div class="theme-swatch-colors">
        <span style="background:${c.bg}"></span>
        <span style="background:${c.panel}"></span>
        <span style="background:${c.fg}"></span>
        <span style="background:${c.red}"></span>
      </div>
      ${THEME_LABELS[name] || name}
    </div>
  `).join('');

  // Render custom theme swatches into separate card
  const userGrid = document.getElementById('themeUserGrid');
  const userCard = document.getElementById('themeUserCard');
  const customEntries = Object.entries(customThemes);
  if (customEntries.length > 0 && userGrid && userCard) {
    userCard.style.display = '';
    userGrid.innerHTML = customEntries.map(([name, c]) => `
      <div class="theme-swatch${name === activeName ? ' active' : ''}" data-theme="${esc(name)}" data-custom="1">
        <div class="theme-swatch-colors">
          <span style="background:${esc(String(c.bg || ''))}"></span>
          <span style="background:${esc(String(c.panel || ''))}"></span>
          <span style="background:${esc(String(c.fg || ''))}"></span>
          <span style="background:${esc(String(c.red || ''))}"></span>
        </div>
        <span class="theme-swatch-name">${esc(name)}</span>
        <button type="button" class="theme-delete-btn" data-delete="${esc(name)}" title="Delete theme"><svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg></button>
      </div>
    `).join('');
  } else if (userCard) {
    userCard.style.display = 'none';
  }

  // Helper: save with current font/density/bgPattern from UI selects
  function _getOpts() {
    const opts = {};
    const fs = document.getElementById('theme-font-select');
    const ds = document.getElementById('theme-density-select');
    const ps = document.getElementById('theme-bg-pattern-select');
    const ec = document.getElementById('theme-bg-effect-color');
    const es = document.getElementById('theme-bg-intensity');
    const sz = document.getElementById('theme-bg-size');
    if (fs) opts.font = fs.value;
    if (ds) opts.density = ds.value;
    if (ps) opts.bgPattern = ps.value;
    if (ec) opts.bgEffectColor = ec.value;
    if (es) opts.bgEffectIntensity = parseFloat(es.value) / 100;
    if (sz) opts.bgEffectSize = parseFloat(sz.value) / 100;
    const fr = document.getElementById('theme-frosted-toggle');
    if (fr) opts.frosted = !!fr.checked;
    const fn = document.getElementById('theme-finish-select');
    if (fn) opts.finish = fn.value;
    return opts;
  }
  function _saveFull(name, colors) { save(name, colors, _getOpts()); }

  // Click handlers for all swatches (preset + custom) across both grids
  const allGrids = [grid, userGrid].filter(Boolean);
  function clearAllActive() { allGrids.forEach(g => g.querySelectorAll('.theme-swatch').forEach(s => s.classList.remove('active'))); }
  allGrids.forEach(g => {
    g.querySelectorAll('.theme-swatch').forEach(sw => {
      sw.addEventListener('keydown', (e) => {
        if (e.target !== sw || (e.key !== 'Enter' && e.key !== ' ')) return;
        e.preventDefault();
        sw.click();
      });
      sw.addEventListener('click', (e) => {
        if (e.target.closest('.theme-delete-btn')) return;
        const name = sw.dataset.theme;
        const colors = sw.dataset.custom ? customThemes[name] : THEMES[name];
        if (!colors) return;
        _noteBgTheme(name);   // `P9-16`: before the pattern, which may draw for it
        applyColors(colors);
        clearAllActive();
        sw.classList.add('active');
        syncPickers(colors);
        const ct = sw.dataset.custom ? customThemes[name] : null;
        const f = ct && ct.font ? ct.font : DEFAULT_FONT;
        const d = ct && ct.density ? ct.density : DEFAULT_DENSITY;
        const p = ct && ct.bgPattern ? ct.bgPattern : (THEME_DEFAULT_PATTERN[name] || 'none');
        const ec = ct && ct.bgEffectColor ? ct.bgEffectColor : (THEME_DEFAULT_EFFECT_COLOR[name] || '');
        const ei = (ct && ct.bgEffectIntensity !== undefined) ? ct.bgEffectIntensity : (THEME_DEFAULT_INTENSITY[name] !== undefined ? THEME_DEFAULT_INTENSITY[name] : 1);
        const sz = (ct && ct.bgEffectSize !== undefined) ? ct.bgEffectSize : 1;
        const fr = (ct && ct.frosted !== undefined)
          ? !!ct.frosted
          : (THEME_DEFAULT_FROSTED[name] === true);
        const fin = (ct && FINISHES.includes(ct.finish)) ? ct.finish : defaultFinishFor(name);
        applyFinish(fin);
        applyFontDensity(f, d);
        applyBgEffectColor(ec);
        applyBgEffectIntensity(ei);
        applyBgEffectSize(sz);
        applyFrostedGlass(fr);
        applyBgPattern(p);
        const fs = document.getElementById('theme-font-select');
        const ds = document.getElementById('theme-density-select');
        const ps = document.getElementById('theme-bg-pattern-select');
        const ecs = document.getElementById('theme-bg-effect-color');
        const eis = document.getElementById('theme-bg-intensity');
        const szs = document.getElementById('theme-bg-size');
        const frs = document.getElementById('theme-frosted-toggle');
        if (fs) fs.value = f;
        if (ds) ds.value = d;
        if (ps) ps.value = p;
        if (ecs) ecs.value = ec || colors.fg || '#9cdef2';
        if (eis) eis.value = String(Math.round(ei * 100));
        if (szs) szs.value = String(Math.round(sz * 100));
        if (frs) frs.checked = fr;
        const fns = document.getElementById('theme-finish-select');
        if (fns) fns.value = fin;
        save(name, colors, { font: f, density: d, bgPattern: p, bgEffectColor: ec, bgEffectIntensity: ei, bgEffectSize: sz, frosted: fr, finish: fin });
      });
    });
    g.querySelectorAll('.theme-delete-btn').forEach(btn => {
      btn.addEventListener('click', async (e) => {
        e.stopPropagation();
        const name = btn.dataset.delete;
        if (uiModule && uiModule.styledConfirm) {
          if (!await uiModule.styledConfirm(`Delete theme "${name}"?`, { confirmText: 'Delete', danger: true })) return;
        }
        deleteCustomTheme(name);
      });
    });
  });

  // Init color pickers from current theme and apply syntax colors
  const currentColors = saved ? saved.colors : THEMES[defaultThemeName()];
  applyColors(currentColors);
  syncPickers(currentColors);

  // Reference colors for per-picker reset (the theme you started from)
  const refName = saved ? saved.name : defaultThemeName();
  const refColors = THEMES[refName] || customThemes[refName] || currentColors;
  const refDefaults = computeAdvancedDefaults(refColors);

  // Sync reset button visibility based on whether color differs from reference
  function syncResetButtons() {
    document.querySelectorAll('.color-reset-btn[data-reset]').forEach(btn => {
      const key = btn.dataset.reset;
      const picker = document.getElementById(pickerIds[key]);
      if (picker && refColors[key]) {
        btn.classList.toggle('changed', picker.value.toLowerCase() !== refColors[key].toLowerCase());
      }
    });
    document.querySelectorAll('.color-reset-btn[data-reset-adv]').forEach(btn => {
      const key = btn.dataset.resetAdv;
      const picker = document.getElementById('adv-' + key);
      const ref = refDefaults[key] || '';
      if (picker && ref) {
        btn.classList.toggle('changed', picker.value.toLowerCase() !== ref.toLowerCase());
      }
    });
  }

  // Color picker live updates.
  // NOTE: do NOT clone the input. attachColorPicker installed a value-getter
  // override + a mousedown handler on this exact element; cloning would orphan
  // both. Use a one-time bind flag instead.
  const pickerIds = { bg: 'clr-bg', fg: 'clr-fg', panel: 'clr-panel', border: 'clr-border', red: 'clr-red' };
  Object.entries(pickerIds).forEach(([key, id]) => {
    const el = document.getElementById(id);
    if (!el || el.dataset.themeBound === '1') return;
    el.dataset.themeBound = '1';
    el.addEventListener('input', () => {
      // Capture the OLD basic palette before we read the new picker values.
      // Used below to decide which advanced pickers carry a real user-set
      // override (value differs from the OLD computed default) vs. ones
      // that are just stale-default and should auto-refresh.
      const _oldColors = {};
      Object.entries(pickerIds).forEach(([k, pid]) => {
        // Picker value HAS already changed (input fired) for the one the
        // user touched. For that one, reading the current value gives the
        // NEW color, which is fine — _oldDefaults uses the rest. We use
        // computeAdvancedDefaults({...new}) once for the new defaults, and
        // the CSS variables for the OLD defaults.
      });
      const _rs = getComputedStyle(document.documentElement);
      _oldColors.bg     = (_rs.getPropertyValue('--bg')    || '').trim();
      _oldColors.fg     = (_rs.getPropertyValue('--fg')    || '').trim();
      _oldColors.panel  = (_rs.getPropertyValue('--panel') || '').trim();
      _oldColors.border = (_rs.getPropertyValue('--border')|| '').trim();
      _oldColors.red    = (_rs.getPropertyValue('--red')   || '').trim();
      const _oldDefaults = computeAdvancedDefaults(_oldColors);

      const colors = {};
      Object.entries(pickerIds).forEach(([k, pid]) => {
        colors[k] = document.getElementById(pid).value;
      });

      // Build the advanced override map: only pickers whose value differs
      // from the OLD default count as user-set. Untouched pickers (still
      // matching the old default) get auto-updated to the NEW default so
      // they keep tracking the basic palette (e.g. Send Btn follows Accent).
      const _newDefaults = computeAdvancedDefaults(colors);
      const _adv = {};
      let _hasAdv = false;
      // Normalize color strings to lowercase 6-char hex so getComputedStyle
      // values (which keep whatever was set — could be #abc, #ABCDEF, or
      // rgb()) compare correctly against color-input pickers (always
      // #rrggbb lowercase). Without this, every advanced picker reads as
      // "user-set" and we'd revert to the v161 bug.
      const _norm = (raw) => {
        let h = String(raw || '').trim().toLowerCase();
        if (!h) return '';
        // rgb(r,g,b) or rgba(r,g,b,a)
        const rgb = h.match(/^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)/);
        if (rgb) {
          const hx = n => Math.max(0, Math.min(255, parseInt(n, 10))).toString(16).padStart(2, '0');
          return '#' + hx(rgb[1]) + hx(rgb[2]) + hx(rgb[3]);
        }
        if (h[0] !== '#') h = '#' + h;
        // Expand #rgb → #rrggbb
        if (/^#[0-9a-f]{3}$/.test(h)) {
          return '#' + h[1] + h[1] + h[2] + h[2] + h[3] + h[3];
        }
        return h;
      };
      for (const { key } of ADV_KEYS) {
        const pEl = document.getElementById('adv-' + key);
        if (!pEl) continue;
        if (_norm(pEl.value) !== _norm(_oldDefaults[key])) {
          _adv[key] = pEl.value;
          _hasAdv = true;
        } else {
          // Untouched — slide to the new default so it tracks the new palette.
          pEl.value = _newDefaults[key];
        }
      }
      if (_hasAdv) colors.advanced = _adv;
      applyColors(colors);
      // Auto-save: if the active theme is one of the user's custom themes,
      // route changes back into it so renaming/reloading keeps the edits.
      // Otherwise fall back to the transient 'custom' slot (existing behavior).
      const _activeSaved = getSaved();
      const _activeName = _activeSaved && _activeSaved.name;
      const _customMap = _loadCustomThemes();
      if (_activeName && _customMap && _customMap[_activeName]) {
        // Preserve advanced/opts keys that aren't part of basic colors.
        saveCustomTheme(_activeName, colors, {
          font: _activeSaved.font, density: _activeSaved.density,
          bgPattern: _activeSaved.bgPattern, bgEffectColor: _activeSaved.bgEffectColor,
          bgEffectIntensity: _activeSaved.bgEffectIntensity,
          bgEffectSize: _activeSaved.bgEffectSize,
        });
        _saveFull(_activeName, colors);
      } else {
        _saveFull('custom', colors);
      }
      _flashAutosaved();
      grid.querySelectorAll('.theme-swatch').forEach(s => s.classList.remove('active'));
      syncResetButtons();
    });
  });

  // Save custom theme — inline input
  const saveNameInputOld = document.getElementById('theme-save-name');
  const saveGoBtnOld = document.getElementById('theme-save-go');
  const saveError = document.getElementById('theme-save-error');
  if (saveGoBtnOld && saveNameInputOld) {
    const newGoBtn = saveGoBtnOld.cloneNode(true);
    saveGoBtnOld.parentNode.replaceChild(newGoBtn, saveGoBtnOld);
    const newNameInput = saveNameInputOld.cloneNode(true);
    saveNameInputOld.parentNode.replaceChild(newNameInput, saveNameInputOld);
    const doSave = () => {
      saveError.style.display = 'none';
      const name = newNameInput.value.trim();
      if (!name) { saveError.textContent = 'Enter a name.'; saveError.style.display = 'block'; return; }
      const slug = name.toLowerCase().replace(/\s+/g, '-').replace(/[^a-z0-9-]/g, '');
      if (!slug) { saveError.textContent = 'Invalid name.'; saveError.style.display = 'block'; return; }
      if (THEMES[slug]) { saveError.textContent = 'Cannot overwrite a built-in theme.'; saveError.style.display = 'block'; return; }
      const colors = {};
      const pickerIds2 = { bg: 'clr-bg', fg: 'clr-fg', panel: 'clr-panel', border: 'clr-border', red: 'clr-red' };
      Object.entries(pickerIds2).forEach(([k, pid]) => { colors[k] = document.getElementById(pid).value; });
      const adv = {};
      const defaults = computeAdvancedDefaults(colors);
      let hasAdv = false;
      for (const { key } of ADV_KEYS) {
        const el = document.getElementById('adv-' + key);
        if (el && el.value !== defaults[key]) { adv[key] = el.value; hasAdv = true; }
      }
      if (hasAdv) colors.advanced = adv;
      const opts = _getOpts();
      const result = saveCustomTheme(slug, colors, opts);
      if (result === 'limit') { saveError.textContent = 'Max ' + MAX_CUSTOM_THEMES + ' custom themes. Delete one first.'; saveError.style.display = 'block'; return; }
      save(slug, colors, opts);
      newNameInput.value = '';
      _flashAutosaved('Theme saved');
      uiModule.showToast?.('Theme saved');
      const prevHtml = newGoBtn.innerHTML;
      newGoBtn.disabled = true;
      newGoBtn.innerHTML = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg><span>Saved</span>';
      setTimeout(() => {
        newGoBtn.disabled = false;
        newGoBtn.innerHTML = prevHtml;
      }, 1200);
    };
    newGoBtn.addEventListener('click', doSave);
    newNameInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') doSave(); });
  }

  // Reset button
  const resetBtn = document.getElementById('theme-reset-btn');
  if (resetBtn) {
    const newReset = resetBtn.cloneNode(true);
    resetBtn.parentNode.replaceChild(newReset, resetBtn);
    newReset.addEventListener('click', () => {
      Storage.remove(LS_KEY);
      const defName = defaultThemeName();
      const colors = THEMES[defName];
      applyColors(colors);
      syncPickers(colors);
      applyFontDensity(DEFAULT_FONT, DEFAULT_DENSITY);
      applyFrostedGlass(false);
      const fin = applyFinish(defaultFinishFor(defName));
      applyBgPattern('none');
      const frs = document.getElementById('theme-frosted-toggle');
      const fns = document.getElementById('theme-finish-select');
      if (frs) frs.checked = false;
      if (fns) fns.value = fin;
      const fs = document.getElementById('theme-font-select');
      const ds = document.getElementById('theme-density-select');
      const ps = document.getElementById('theme-bg-pattern-select');
      if (fs) fs.value = DEFAULT_FONT;
      if (ds) ds.value = DEFAULT_DENSITY;
      if (ps) ps.value = 'none';
      grid.querySelectorAll('.theme-swatch').forEach(s => s.classList.remove('active'));
      const defSwatch = grid.querySelector(`[data-theme="${defName}"]`);
      if (defSwatch) defSwatch.classList.add('active');
    });
  }

  // Advanced section toggle
  const advToggle = document.getElementById('theme-adv-toggle');
  const advSection = document.getElementById('themeAdvanced');
  if (advToggle && advSection) {
    const newToggle = advToggle.cloneNode(true);
    advToggle.parentNode.replaceChild(newToggle, advToggle);
    newToggle.addEventListener('click', () => {
      advSection.classList.toggle('hidden');
      newToggle.classList.toggle('open');
      // Re-scan rows so advanced color inputs get the hover-highlight too.
      const root = document.getElementById('theme-tab-customize');
      if (root) root.dataset.zoneBound = '';
      initThemeZoneHighlight();
    });
  }
  // Wire hover-highlights on color rows so the user sees which UI zone
  // each input edits.
  initThemeZoneHighlight();

  // Advanced color picker live updates
  function readCurrentColors() {
    const pickerIds2 = { bg: 'clr-bg', fg: 'clr-fg', panel: 'clr-panel', border: 'clr-border', red: 'clr-red' };
    const c = {};
    Object.entries(pickerIds2).forEach(([k, pid]) => { c[k] = document.getElementById(pid).value; });
    return c;
  }

  function readAdvanced() {
    const adv = {};
    const base = readCurrentColors();
    const defaults = computeAdvancedDefaults(base);
    let hasOverrides = false;
    for (const { key } of ADV_KEYS) {
      const el = document.getElementById('adv-' + key);
      if (!el) continue;
      const v = (el.value || '').toLowerCase();
      // Skip empty or never-populated inputs so we don't accidentally store
      // them as overrides (and then write '#000000' to the CSS var).
      if (!v || !/^#[0-9a-f]{6}$/.test(v)) continue;
      if (v !== (defaults[key] || '').toLowerCase()) {
        adv[key] = el.value;
        hasOverrides = true;
      }
    }
    return hasOverrides ? adv : undefined;
  }

  for (const { key } of ADV_KEYS) {
    const el = document.getElementById('adv-' + key);
    if (!el || el.dataset.themeBound === '1') continue;
    el.dataset.themeBound = '1';
    el.addEventListener('input', () => {
      const base = readCurrentColors();
      base.advanced = readAdvanced();
      applyColors(base);
      // Same auto-save routing as the basic color inputs above — write
      // to the active custom theme if there is one, else fall back to
      // the transient 'custom' slot.
      const _activeSaved = getSaved();
      const _activeName = _activeSaved && _activeSaved.name;
      const _customMap = _loadCustomThemes();
      if (_activeName && _customMap && _customMap[_activeName]) {
        saveCustomTheme(_activeName, base, {
          font: _activeSaved.font, density: _activeSaved.density,
          bgPattern: _activeSaved.bgPattern, bgEffectColor: _activeSaved.bgEffectColor,
          bgEffectIntensity: _activeSaved.bgEffectIntensity,
          bgEffectSize: _activeSaved.bgEffectSize,
        });
        _saveFull(_activeName, base);
      } else {
        _saveFull('custom', base);
      }
      _flashAutosaved();
      grid.querySelectorAll('.theme-swatch').forEach(s => s.classList.remove('active'));
      syncResetButtons();
    });
  }

  // Clear advanced overrides button
  const advClearBtn = document.getElementById('theme-adv-clear');
  if (advClearBtn) {
    const newClear = advClearBtn.cloneNode(true);
    advClearBtn.parentNode.replaceChild(newClear, advClearBtn);
    newClear.addEventListener('click', () => {
      const base = readCurrentColors();
      delete base.advanced;
      applyColors(base);
      _saveFull('custom', base);
      syncAdvancedPickers(base);
      syncResetButtons();
    });
  }

  // Per-picker reset buttons (base colors)
  document.querySelectorAll('.color-reset-btn[data-reset]').forEach(btn => {
    const newBtn = btn.cloneNode(true);
    btn.parentNode.replaceChild(newBtn, btn);
    newBtn.addEventListener('click', () => {
      const key = newBtn.dataset.reset;
      const picker = document.getElementById(pickerIds[key]);
      if (picker && refColors[key]) {
        picker.value = refColors[key];
        picker.dispatchEvent(new Event('input'));
      }
    });
  });

  // Effect color reset button
  document.querySelectorAll('.color-reset-btn[data-reset-effect]').forEach(btn => {
    const newBtn = btn.cloneNode(true);
    btn.parentNode.replaceChild(newBtn, btn);
    newBtn.addEventListener('click', () => {
      const ec = document.getElementById('theme-bg-effect-color');
      if (ec) {
        const fg = currentColors.fg || '#9cdef2';
        ec.value = fg;
        applyBgEffectColor('');
        const s = getSaved(); if (s) _saveFull(s.name, s.colors);
      }
    });
  });

  // Per-picker reset buttons (advanced colors)
  document.querySelectorAll('.color-reset-btn[data-reset-adv]').forEach(btn => {
    const newBtn = btn.cloneNode(true);
    btn.parentNode.replaceChild(newBtn, btn);
    newBtn.addEventListener('click', () => {
      const key = newBtn.dataset.resetAdv;
      const picker = document.getElementById('adv-' + key);
      if (picker) {
        picker.value = refDefaults[key] || computeAdvancedDefaults(refColors)[key];
        picker.dispatchEvent(new Event('input'));
      }
    });
  });

  // Initial sync of reset button visibility
  syncResetButtons();

  // Font, density, background pattern controls
  const _initFont = (saved && saved.font) || DEFAULT_FONT;
  const _initDensity = (saved && saved.density) || DEFAULT_DENSITY;
  const _initPattern = (saved && saved.bgPattern) || (saved && THEME_DEFAULT_PATTERN[saved.name]) || 'none';
  const _initEffectColor = (saved && saved.bgEffectColor) || (saved && THEME_DEFAULT_EFFECT_COLOR[saved.name]) || '';
  const _initEffectIntensity = (saved && saved.bgEffectIntensity !== undefined)
    ? saved.bgEffectIntensity
    : (saved && THEME_DEFAULT_INTENSITY[saved.name] !== undefined ? THEME_DEFAULT_INTENSITY[saved.name] : 1);
  const _initEffectSize = (saved && saved.bgEffectSize !== undefined) ? saved.bgEffectSize : 1;
  const _initFrosted = (saved && saved.frosted !== undefined)
    ? !!saved.frosted
    : (saved && THEME_DEFAULT_FROSTED[saved.name] === true);
  applyFontDensity(_initFont, _initDensity);
  applyBgEffectColor(_initEffectColor);
  applyBgEffectIntensity(_initEffectIntensity);
  applyBgEffectSize(_initEffectSize);
  applyFrostedGlass(_initFrosted);
  const _initFinish = applyFinish(savedFinish(saved));
  _noteBgTheme(saved && saved.name);   // `P9-16`
  applyBgPattern(_initPattern);

  const fontSelect = document.getElementById('theme-font-select');
  const densitySelect = document.getElementById('theme-density-select');
  const patternSelect = document.getElementById('theme-bg-pattern-select');

  if (fontSelect) {
    const nf = fontSelect.cloneNode(true); fontSelect.parentNode.replaceChild(nf, fontSelect);
    nf.value = _initFont;
    nf.addEventListener('change', () => {
      applyFontDensity(nf.value, document.getElementById('theme-density-select').value);
      const s = getSaved(); if (s) _saveFull(s.name, s.colors);
    });
    // Fetch custom fonts from the server and populate dropdown
    loadCustomFonts(nf, _initFont);
    wireFontUpload();
  }
  if (densitySelect) {
    const nd = densitySelect.cloneNode(true); densitySelect.parentNode.replaceChild(nd, densitySelect);
    nd.value = _initDensity;
    nd.addEventListener('change', () => {
      applyFontDensity(document.getElementById('theme-font-select').value, nd.value);
      const s = getSaved(); if (s) _saveFull(s.name, s.colors);
    });
  }
  const textSizeSelect = document.getElementById('theme-text-size-select');
  if (textSizeSelect) {
    const nts = textSizeSelect.cloneNode(true); textSizeSelect.parentNode.replaceChild(nts, textSizeSelect);
    let initScale = DEFAULT_UI_SCALE;
    try { initScale = localStorage.getItem(UI_SCALE_KEY) || DEFAULT_UI_SCALE; } catch (e) {}
    nts.value = initScale;
    applyUiScale(initScale);
    nts.addEventListener('change', () => {
      applyUiScale(nts.value);
      try { localStorage.setItem(UI_SCALE_KEY, nts.value); } catch (e) {}
    });
  }
  _wireStoredSelect('theme-reply-font-select', REPLY_FONT_KEY, applyReplyFont, 'app');
  _wireStoredSelect('theme-code-font-select', CODE_FONT_KEY, applyCodeFont, 'geist-mono');
  if (patternSelect) {
    const np = patternSelect.cloneNode(true); patternSelect.parentNode.replaceChild(np, patternSelect);
    np.value = _initPattern;
    np.addEventListener('change', () => {
      applyBgPattern(np.value);
      const s = getSaved(); if (s) _saveFull(s.name, s.colors);
    });
  }

  const effectColorPicker = document.getElementById('theme-bg-effect-color');
  if (effectColorPicker) {
    effectColorPicker.value = _initEffectColor || currentColors.fg || '#9cdef2';
    effectColorPicker.addEventListener('input', () => {
      applyBgEffectColor(effectColorPicker.value);
      const s = getSaved(); if (s) _saveFull(s.name, s.colors);
    });
  }

  const intensitySlider = document.getElementById('theme-bg-intensity');
  if (intensitySlider) {
    intensitySlider.value = String(Math.round(_initEffectIntensity * 100));
    intensitySlider.addEventListener('input', () => {
      applyBgEffectIntensity(parseFloat(intensitySlider.value) / 100);
      const s = getSaved(); if (s) _saveFull(s.name, s.colors);
    });
  }

  const sizeSlider = document.getElementById('theme-bg-size');
  if (sizeSlider) {
    sizeSlider.value = String(Math.round(_initEffectSize * 100));
    sizeSlider.addEventListener('input', () => {
      applyBgEffectSize(parseFloat(sizeSlider.value) / 100);
      const s = getSaved(); if (s) _saveFull(s.name, s.colors);
    });
  }

  const frostedToggle = document.getElementById('theme-frosted-toggle');
  if (frostedToggle) {
    frostedToggle.checked = _initFrosted;
    frostedToggle.addEventListener('change', () => {
      applyFrostedGlass(frostedToggle.checked);
      const s = getSaved(); if (s) _saveFull(s.name, s.colors);
    });
  }

  const finishSelect = document.getElementById('theme-finish-select');
  if (finishSelect) {
    const nfin = finishSelect.cloneNode(true); finishSelect.parentNode.replaceChild(nfin, finishSelect);
    nfin.value = _initFinish;
    nfin.addEventListener('change', () => {
      applyFinish(nfin.value);
      // Unlike the options above, a finish picked before any theme is saved
      // is kept: it is saved against the default the person is looking at.
      const s = getSaved();
      const n = s ? s.name : defaultThemeName();
      _saveFull(n, s ? s.colors : THEMES[n]);
    });
  }

  // --- Color Harmony Generator (inside Advanced section) ---
  const harmonyGenBtnEl = document.getElementById('harmony-generate-btn');
  const harmonyAccentEl = document.getElementById('harmony-accent');
  // Make sure the in-house color picker really attached to this one. The
  // global initColorPickers() call earlier in initThemeUI should have grabbed
  // it, but in older sessions / partial loads it sometimes wasn't wrapped —
  // call attachColorPicker idempotently so the popover, suggestions, recents
  // and hex syncing all match every other color row.
  if (harmonyAccentEl) {
    try { attachColorPicker(harmonyAccentEl); } catch (_) {}
  }
  // Keep the hex display chip in sync with whatever the picker reports.
  const _harmonyHex = document.getElementById('harmony-accent-hex');
  if (harmonyAccentEl && _harmonyHex) {
    _harmonyHex.textContent = harmonyAccentEl.value || '#e06c75';
    harmonyAccentEl.addEventListener('input', () => {
      _harmonyHex.textContent = harmonyAccentEl.value;
    });
  }
  if (harmonyGenBtnEl) {
    const newGen = harmonyGenBtnEl.cloneNode(true);
    harmonyGenBtnEl.parentNode.replaceChild(newGen, harmonyGenBtnEl);
    newGen.addEventListener('click', () => {
      const accent = document.getElementById('harmony-accent').value;
      const type = document.getElementById('harmony-type').value;
      const mode = document.getElementById('harmony-mode').value;
      const colors = generateHarmonyColors(accent, type, mode);
      applyColors(colors);
      syncPickers(colors);
      _saveFull('custom', colors);
      grid.querySelectorAll('.theme-swatch').forEach(s => s.classList.remove('active'));
      const prev = document.getElementById('harmony-preview');
      if (prev) prev.innerHTML = [colors.bg, colors.panel, colors.fg, colors.border, colors.red].map(c => `<span style="background:${c}"></span>`).join('');
    });
  }
  if (harmonyAccentEl) {
    const newAcc = harmonyAccentEl.cloneNode(true);
    harmonyAccentEl.parentNode.replaceChild(newAcc, harmonyAccentEl);
    // Re-attach the in-house color picker to the fresh clone. cloneNode
    // copies the data-cp-attached="1" flag but NOT the listeners, so we
    // have to clear the flag first or attachColorPicker bails as a no-op.
    delete newAcc.dataset.cpAttached;
    newAcc.type = 'color'; // clone may have been type=text from prior attach
    try { attachColorPicker(newAcc); } catch (_) {}
    newAcc.addEventListener('input', () => {
      const type = document.getElementById('harmony-type').value;
      const mode = document.getElementById('harmony-mode').value;
      const colors = generateHarmonyColors(newAcc.value, type, mode);
      const prev = document.getElementById('harmony-preview');
      if (prev) prev.innerHTML = [colors.bg, colors.panel, colors.fg, colors.border, colors.red].map(c => `<span style="background:${c}"></span>`).join('');
      // Sync the hex chip beside the picker.
      const hex = document.getElementById('harmony-accent-hex');
      if (hex) hex.textContent = newAcc.value;
    });
  }

  // --- Import / Export ---
  const exportBtnEl = document.getElementById('theme-export-btn');
  const importBtnEl = document.getElementById('theme-import-btn');
  const importAreaEl = document.getElementById('theme-import-area');
  const importActionsEl = document.getElementById('theme-import-actions');
  const importGoEl = document.getElementById('theme-import-go');
  const importCancelEl = document.getElementById('theme-import-cancel');

  if (exportBtnEl) {
    const newExp = exportBtnEl.cloneNode(true);
    exportBtnEl.parentNode.replaceChild(newExp, exportBtnEl);
    newExp.addEventListener('click', () => {
      const colors = readCurrentColors();
      const adv = readAdvanced();
      if (adv) colors.advanced = adv;
      const cur = getSaved();
      const obj = { name: cur ? cur.name : 'custom', colors };
      // Every option `save()` and `saveCustomTheme()` persist, in the same
      // order they are declared there. The three at the end were missing until
      // 2026-08-30, and the omission was invisible because export produced a
      // file that imported cleanly — it simply came back as a different theme.
      // `frosted` is the one that mattered: the frosted-glass look is a
      // headline feature of this editor, and turning it on, exporting, and
      // importing on another machine silently gave you a theme with the glass
      // off. `bgEffectIntensity` and `bgEffectSize` lost a tuned background
      // pattern back to its defaults the same way.
      //
      // A test pins these three lists — this one, the importer's, and the two
      // save functions' — against each other, so a new option cannot be added
      // to storage and forgotten here again.
      if (cur && cur.font) obj.font = cur.font;
      if (cur && cur.density) obj.density = cur.density;
      if (cur && cur.bgPattern) obj.bgPattern = cur.bgPattern;
      if (cur && cur.bgEffectColor) obj.bgEffectColor = cur.bgEffectColor;
      if (cur && cur.bgEffectIntensity !== undefined) obj.bgEffectIntensity = cur.bgEffectIntensity;
      if (cur && cur.bgEffectSize !== undefined) obj.bgEffectSize = cur.bgEffectSize;
      if (cur && cur.frosted !== undefined) obj.frosted = !!cur.frosted;
      if (cur && cur.finish !== undefined) obj.finish = cur.finish;
      const json = JSON.stringify(obj, null, 2);
      const blob = new Blob([json], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'pantheon_' + (obj.name || 'theme') + '.json';
      a.click();
      URL.revokeObjectURL(url);
      newExp.innerHTML = '&#x2713; Downloaded!';
      setTimeout(() => { newExp.innerHTML = '&#x2913; Export'; }, 1500);
    });
  }

  if (importBtnEl && importAreaEl && importActionsEl) {
    const newImp = importBtnEl.cloneNode(true);
    importBtnEl.parentNode.replaceChild(newImp, importBtnEl);
    newImp.addEventListener('click', () => {
      importAreaEl.classList.toggle('hidden');
      importActionsEl.classList.toggle('hidden');
      importAreaEl.value = '';
      saveError.style.display = 'none';
    });
  }

  if (importGoEl && importAreaEl) {
    const newGo = importGoEl.cloneNode(true);
    importGoEl.parentNode.replaceChild(newGo, importGoEl);
    newGo.addEventListener('click', () => {
      saveError.style.display = 'none';
      let parsed;
      try { parsed = JSON.parse(importAreaEl.value.trim()); }
      catch { saveError.textContent = 'Invalid JSON.'; saveError.style.display = 'block'; return; }
      let colors = parsed.colors || parsed;
      const name = parsed.name || 'imported';
      const required = ['bg', 'fg', 'panel', 'border', 'red'];
      const missing = required.filter(k => !colors[k]);
      if (missing.length) { saveError.textContent = 'Missing: ' + missing.join(', '); saveError.style.display = 'block'; return; }
      const hexRe = /^#[0-9a-fA-F]{6}$/;
      for (const k of required) {
        if (!hexRe.test(colors[k])) { saveError.textContent = 'Bad hex for ' + k; saveError.style.display = 'block'; return; }
      }
      const colorData = { bg: colors.bg, fg: colors.fg, panel: colors.panel, border: colors.border, red: colors.red };
      if (colors.advanced && typeof colors.advanced === 'object') colorData.advanced = colors.advanced;
      const slug = name.toLowerCase().replace(/\s+/g, '-').replace(/[^a-z0-9-]/g, '') || 'imported';
      const opts = {};
      // Mirrors the exporter above. An older export carries only the first
      // four and still imports correctly — the three below are read with
      // `!== undefined` rather than truthiness precisely so that a file
      // without them leaves the defaults alone, and a file that says
      // `frosted: false` or `bgEffectIntensity: 0` is obeyed rather than
      // ignored.
      if (parsed.font) opts.font = parsed.font;
      if (parsed.density) opts.density = parsed.density;
      if (parsed.bgPattern) opts.bgPattern = parsed.bgPattern;
      if (parsed.bgEffectColor) opts.bgEffectColor = parsed.bgEffectColor;
      if (parsed.bgEffectIntensity !== undefined) opts.bgEffectIntensity = Number(parsed.bgEffectIntensity);
      if (parsed.bgEffectSize !== undefined) opts.bgEffectSize = Number(parsed.bgEffectSize);
      if (parsed.frosted !== undefined) opts.frosted = !!parsed.frosted;
      if (parsed.finish !== undefined && FINISHES.includes(parsed.finish)) opts.finish = parsed.finish;
      const result = saveCustomTheme(slug, colorData, opts);
      if (result === 'limit') { saveError.textContent = 'Max ' + MAX_CUSTOM_THEMES + ' custom themes. Delete one first.'; saveError.style.display = 'block'; return; }
      save(slug, colorData, opts);
      applyColors(colorData);
      applyFontDensity(opts.font || DEFAULT_FONT, opts.density || DEFAULT_DENSITY);
      applyBgEffectColor(opts.bgEffectColor || '');
      if (opts.bgEffectIntensity !== undefined) applyBgEffectIntensity(opts.bgEffectIntensity);
      if (opts.bgEffectSize !== undefined) applyBgEffectSize(opts.bgEffectSize);
      // Applied before the pattern: the canvas animators read the intensity
      // and size off the custom properties when they start, so setting them
      // after `applyBgPattern` would leave the first frames on the old values.
      applyFrostedGlass(!!opts.frosted);
      applyFinish(opts.finish || DEFAULT_FINISH);
      _noteBgTheme(slug);   // `P9-16`
      applyBgPattern(opts.bgPattern || 'none');
      importAreaEl.classList.add('hidden');
      importActionsEl.classList.add('hidden');
    });
  }

  if (importCancelEl && importAreaEl && importActionsEl) {
    const newCancel = importCancelEl.cloneNode(true);
    importCancelEl.parentNode.replaceChild(newCancel, importCancelEl);
    newCancel.addEventListener('click', () => {
      importAreaEl.classList.add('hidden');
      importActionsEl.classList.add('hidden');
      importAreaEl.value = '';
      saveError.style.display = 'none';
    });
  }

  // Theme popup now uses standard modal frame (not draggable)
}

// ── Zone highlighter ───────────────────────────────────────────────────
// Maps each color input id to a selector for the part of the UI it affects.
// When the user hovers the color row, we overlay a translucent box on the
// matching elements so it's obvious what's being edited.
//
// Every `adv-` key here must be a key `ADV_KEYS` carries, because that is
// what decides which `adv-*` inputs index.html holds — an entry for a key
// `ADV_KEYS` lacks describes a row that does not exist. It need not be the
// whole of `ADV_KEYS`: a key with no entry here just gets no hover highlight,
// which is `brandMixTo` and `hamburgerColor` today. P1-02, 2026-08-30: the
// four entries removed (`adv-sectionAccent`, `adv-toggleBg`,
// `adv-accentPrimary`, `adv-accentError`) were dead lookups of that first
// kind, and the same four keys the first-paint script wrote and nothing
// maintained.
const _THEME_ZONE_MAP = {
  'clr-bg':            'body',
  'clr-fg':            '.msg .body, .chat-input-bar',
  'clr-panel':         '.sidebar',
  'clr-border':        '.chat-input-bar, .sidebar, .msg .body',
  'clr-red':           '.send-btn, .icon-rail-btn.active',
  'theme-bg-effect-color': 'body',
  'adv-userBubbleBg':  '.msg.msg-user .body',
  'adv-aiBubbleBg':    '.msg.msg-ai .body',
  'adv-bubbleBorder':  '.msg .body',
  'adv-sidebarBg':     '.sidebar',
  'adv-brandColor':    '#sidebar-brand-btn',
  // `P9-13`. The two `ADV_KEYS` this map lacked, which is why hovering those
  // two rows did nothing and read as the feature being broken. `B21`'s closure
  // already recorded the map as a documented 12-key subset; it is 14 now and
  // the subset is gone. `--brand-mix-to` is read at exactly one rule, the
  // welcome wordmark's gradient, so its zone only exists on a new chat — which
  // is what the hint below is for.
  'adv-brandMixTo':    '#welcome-screen .welcome-name',
  'adv-hamburgerColor': '.hamburger-btn',
  'adv-inputBg':       '#message',
  'adv-inputBorder':   '.chat-input-bar',
  'adv-sendBtnBg':     '.send-btn',
  'adv-sendBtnHover':  '.send-btn',
  'adv-codeBg':        'pre, code',
  'adv-codeFg':        'pre code, p code',
  'adv-toggleActive':  '.mode-toggle-btn.active, .admin-switch input:checked + .admin-slider',
};

//: `P9-13`. Answers **how many** elements it outlined, because zero is a real
//: answer a person needs: `--brand-mix-to`'s only consumer is the welcome
//: wordmark, so hovering that row on an open conversation correctly outlines
//: nothing — and silence cannot be told from a broken feature.
function _showThemeZoneHighlight(selector) {
  _clearThemeZoneHighlight();
  if (!selector) return 0;
  let els;
  try { els = document.querySelectorAll(selector); }
  catch { return 0; }
  let drawn = 0;
  els.forEach(el => {
    // Skip elements inside the theme modal — highlighting itself is noise.
    if (el.closest && el.closest('#theme-modal')) return;
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return;
    const overlay = document.createElement('div');
    overlay.className = 'theme-zone-highlight';
    overlay.style.top    = (r.top - 2) + 'px';
    overlay.style.left   = (r.left - 2) + 'px';
    overlay.style.width  = (r.width + 4) + 'px';
    overlay.style.height = (r.height + 4) + 'px';
    document.body.appendChild(overlay);
    drawn += 1;
  });
  return drawn;
}

function _clearThemeZoneHighlight() {
  document.querySelectorAll('.theme-zone-highlight').forEach(el => el.remove());
}

let _flashTimer = null;
function _flashAutosaved(label = 'Auto-saved') {
  let pill = document.getElementById('theme-autosaved-pill');
  if (!pill) {
    pill = document.createElement('div');
    pill.id = 'theme-autosaved-pill';
    pill.className = 'theme-autosaved-pill';
    pill.innerHTML = '<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg><span></span>';
    // Anchor inside the customize tab so it floats with the form.
    const customizeTab = document.getElementById('theme-tab-customize');
    (customizeTab || document.body).appendChild(pill);
  }
  const labelEl = pill.querySelector('span');
  if (labelEl) labelEl.textContent = label;
  pill.classList.add('visible');
  clearTimeout(_flashTimer);
  _flashTimer = setTimeout(() => pill.classList.remove('visible'), 1100);
}

// Wire hover-to-highlight on every color row inside the theme modal. Call
// once after the modal markup is in the DOM. Idempotent.
export function initThemeZoneHighlight() {
  const root = document.getElementById('theme-tab-customize');
  if (!root || root.dataset.zoneBound === '1') return;
  root.dataset.zoneBound = '1';

  // `P9-13`. One line, under the colour grid, that says what the hover does
  // and what it means when it does nothing. The feature has worked since it
  // was written and nothing announced it; the row calls it the best
  // explainability feature in the app, with no label, legend or hint.
  //
  // **Zero outlined is a real answer and has to be said.** `--brand-mix-to`'s
  // only consumer is the welcome wordmark, so hovering that row with a
  // conversation open outlines nothing — correctly. A row whose colour has no
  // zone at all is a third case, and it is named rather than left silent: a
  // feature that is sometimes quiet is one a person stops trusting.
  const hint = document.getElementById('theme-zone-hint');
  const say = (text) => {
    if (!hint) return;
    hint.textContent = text || hint.dataset.default || '';
  };
  const labelOf = (row) => {
    const el = row.querySelector('label');
    const text = (el && el.textContent || '').trim();
    // Some rows label with an icon and carry the words in `title`.
    return text || (el && el.getAttribute('title')) || 'this colour';
  };

  root.querySelectorAll('.color-row').forEach(row => {
    const input = row.querySelector('input[type="color"]');
    if (!input) return;
    const sel = _THEME_ZONE_MAP[input.id];
    const enter = () => {
      if (!sel) {
        say(`${labelOf(row)} has no preview — it is not drawn on this screen.`);
        return;
      }
      const drawn = _showThemeZoneHighlight(sel);
      say(drawn
        ? `Outlined: ${labelOf(row)}.`
        : `${labelOf(row)} is not on screen right now, so there is nothing to outline.`);
    };
    const leave = () => { _clearThemeZoneHighlight(); say(''); };
    row.addEventListener('mouseenter', enter);
    row.addEventListener('mouseleave', leave);
    // Also trigger when the picker actually opens (input focus), which is the
    // keyboard path: a person tabbing to a row gets the same answer, and the
    // hint is `aria-live` so it is heard rather than only seen.
    input.addEventListener('focus', enter);
    input.addEventListener('blur', leave);
  });
  // Clear highlight when the modal closes.
  const modal = document.getElementById('theme-modal');
  if (modal) {
    new MutationObserver(() => {
      if (modal.classList.contains('hidden')) {
        _clearThemeZoneHighlight();
        const h = document.getElementById('theme-zone-hint');
        if (h) h.textContent = h.dataset.default || '';
      }
    }).observe(modal, { attributes: true, attributeFilter: ['class'] });
  }
}

// Generic draggable helper for fixed-position elements
// Thin wrapper around the shared makeWindowDraggable helper. Existing
// callers pass (el, handle) — `el` is what gets moved, `handle` is the
// drag handle. No fullscreen support (none of these consumers wanted it).
export function makeDraggable(el, handle) {
  if (!el || !handle) return;
  const dockTarget = (el.closest && el.closest('.modal')) || el;
  const dragOptions = {
    content: el,
    header: handle,
    // Don't start a window-drag when the user grabs an interactive control
    // in the header — e.g. the theme opacity slider now lives next to the
    // title, and dragging its thumb must move the slider, not the window.
    skipSelector: 'button, input, select, .theme-opacity-wrap',
  };
  // `B810`: the Theme window's top-edge fullscreen is `tileManager.js`'s (its
  // `_zoneForContent` narrows this window to `fullscreen`); `windowDrag.js`
  // takes no fullscreen callback.
  makeWindowDraggable(dockTarget, dragOptions);
}

export function closePopup() {
  const modal = document.getElementById('theme-modal');
  if (!modal) return;
  const content = modal.querySelector('.modal-content');
  if (content && !content.classList.contains('modal-closing')) {
    content.classList.add('modal-closing');
    // `B1638`. Once, whichever of the animation's end and the 250 ms fallback
    // comes first (`whenShut`, `B1567`): a fallback that won left the
    // listener armed, and the popup's next opening animation shut it.
    whenShut(content, () => {
      modal.classList.add('hidden');
      content.classList.remove('modal-closing');
    });
  } else {
    modal.classList.add('hidden');
  }
}

// Expose for app.js wiring + AI ui_control
export function getCustomThemes() { return _loadCustomThemes(); }

// ── Synapse background effect ──
// Uses the CSS grid pattern as base, overlays fast-moving small light pulses on grid lines
/** The full-screen background canvas for `id`, and its 2D context — or null
 *  when this browser will not give us one.
 *
 *  `P3-19`. All seven animators below opened with the same eight lines:
 *  `document.body.prepend(canvas); const ctx = canvas.getContext('2d');` and
 *  then `ctx.setTransform(...)` on the next line. **`getContext` returns null
 *  rather than throwing** when 2D canvas is unavailable — hardware
 *  acceleration off, a hardened browser profile, a device out of video memory
 *  — so that next line threw a TypeError out of `applyBgPattern`, out of
 *  `applyTheme`, and the theme did not apply at all. A competitor shipped
 *  exactly this and it took their product down outright on those machines,
 *  which is the whole reason this row exists.
 *
 *  Null means the caller returns early **and the `bg-pattern-*` class stays on
 *  the body**, so the pattern degrades to its static styling rather than
 *  failing — which is what the row asks for. The canvas is only inserted once
 *  a context exists, so a browser that refuses one is left with nothing
 *  covering the page. */
function _bgCanvas(id) {
  if (document.getElementById(id)) return null;
  const canvas = document.createElement('canvas');
  canvas.id = id;
  canvas.style.cssText = 'position:fixed;top:0;left:0;width:100%;height:100%;pointer-events:none;z-index:0;';
  // Decorative background effect — hide from assistive tech so screen readers
  // don't announce an empty canvas and axe's "region" rule doesn't flag it.
  canvas.setAttribute('aria-hidden', 'true');
  let ctx = null;
  try { ctx = canvas.getContext('2d'); } catch (_) { ctx = null; }
  if (!ctx) {
    // Said out loud rather than swallowed (`P3-17`): the page still works and
    // the person looking at a background that is not moving deserves a reason.
    // eslint-disable-next-line no-console
    console.warn(`Background pattern "${id}" is static: this browser gave no 2D canvas context.`);
    return null;
  }
  document.body.prepend(canvas);
  return { canvas, ctx };
}

function _initSynapse() {
  const surface = _bgCanvas('synapse-canvas');
  if (!surface) return;
  const { canvas, ctx } = surface;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const GRID = 24; // matches CSS grid size
  const MAX_PULSES = 20;
  const SPEED_MIN = 2;
  const SPEED_MAX = 22;
  const TRAIL_LEN = 12; // pixels of trailing glow

  let W, H, cols, rows, pulses = [];

  function resize() {
    W = window.innerWidth; H = window.innerHeight;
    canvas.width = W * dpr; canvas.height = H * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    cols = Math.ceil(W / GRID); rows = Math.ceil(H / GRID);
  }
  resize();
  const _onResize = () => resize();
  window.addEventListener('resize', _onResize);

  function getColor() {
    const s = getComputedStyle(document.documentElement);
    return s.getPropertyValue('--bg-effect-color').trim() || s.getPropertyValue('--fg').trim() || '#9cdef2';
  }

  function spawnPulse() {
    const speed = SPEED_MIN + Math.random() * (SPEED_MAX - SPEED_MIN);
    if (Math.random() > 0.5) {
      // Horizontal — pick a grid row
      const row = Math.floor(Math.random() * (rows + 1));
      pulses.push({ x: -TRAIL_LEN, y: row * GRID, dx: speed, dy: 0 });
    } else {
      // Vertical — pick a grid column
      const col = Math.floor(Math.random() * (cols + 1));
      pulses.push({ x: col * GRID, y: -TRAIL_LEN, dx: 0, dy: speed });
    }
  }

  function draw() {
    if (!document.body.classList.contains('bg-pattern-synapse')) {
      window.removeEventListener('resize', _onResize);
      canvas.remove();
      return;
    }
    requestAnimationFrame(draw);
    ctx.clearRect(0, 0, W, H);
    const c = getColor();

    // Spawn
    if (pulses.length < MAX_PULSES && Math.random() < 0.12) spawnPulse();

    // Draw pulses as small bright dots with a short trail
    for (let i = pulses.length - 1; i >= 0; i--) {
      const p = pulses[i];
      p.x += p.dx; p.y += p.dy;

      // Off screen — remove
      if (p.x > W + TRAIL_LEN || p.y > H + TRAIL_LEN) { pulses.splice(i, 1); continue; }

      // Trail (line gradient fading behind the dot)
      const tx = p.x - (p.dx > 0 ? TRAIL_LEN : 0);
      const ty = p.y - (p.dy > 0 ? TRAIL_LEN : 0);
      const grad = ctx.createLinearGradient(tx, ty, p.x, p.y);
      grad.addColorStop(0, 'transparent');
      grad.addColorStop(1, c);
      ctx.strokeStyle = grad;
      ctx.globalAlpha = 0.35;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(tx, ty);
      ctx.lineTo(p.x, p.y);
      ctx.stroke();

      // Bright dot at head
      ctx.globalAlpha = 0.55;
      ctx.fillStyle = c;
      ctx.beginPath();
      ctx.arc(p.x, p.y, 1.2, 0, Math.PI * 2);
      ctx.fill();
    }

    ctx.globalAlpha = 1;
  }
  draw();
}

// ── Rain — thin vertical streaks falling ──
function _initRain() {
  const surface = _bgCanvas('rain-canvas');
  if (!surface) return;
  const { canvas, ctx } = surface;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  let W, H;
  const drops = [];
  const MAX_DROPS = 130;

  function resize() {
    W = window.innerWidth; H = window.innerHeight;
    canvas.width = W * dpr; canvas.height = H * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }
  resize();
  const _onResize = () => resize();
  window.addEventListener('resize', _onResize);

  function getColor() {
    const s = getComputedStyle(document.documentElement);
    return s.getPropertyValue('--bg-effect-color').trim() || s.getPropertyValue('--fg').trim() || '#9cdef2';
  }

  function spawn() {
    const len = 20 + Math.random() * 40;
    const speed = 4 + Math.random() * 8;
    drops.push({ x: Math.random() * W, y: -len, len, speed, alpha: 0.32 + Math.random() * 0.28 });
  }

  function draw() {
    if (!document.body.classList.contains('bg-pattern-rain')) {
      window.removeEventListener('resize', _onResize);
      canvas.remove();
      return;
    }
    requestAnimationFrame(draw);
    ctx.clearRect(0, 0, W, H);
    const c = getColor();
    // Intensity also controls rain speed + spawn rate (feels slower/lighter when dim)
    const intenCss = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--bg-effect-intensity'));
    const inten = isNaN(intenCss) ? 1 : intenCss;
    const speedMult = 0.35 + inten * 0.65;
    const sizeMult = _getEffectSize();

    if (drops.length < MAX_DROPS * inten && Math.random() < 0.6 * inten) spawn();

    for (let i = drops.length - 1; i >= 0; i--) {
      const d = drops[i];
      d.y += d.speed * speedMult;
      if (d.y > H + d.len * sizeMult) { drops.splice(i, 1); continue; }

      const effLen = d.len * sizeMult;
      const grad = ctx.createLinearGradient(d.x, d.y - effLen, d.x, d.y);
      grad.addColorStop(0, 'transparent');
      grad.addColorStop(1, c);
      ctx.strokeStyle = grad;
      ctx.globalAlpha = d.alpha;
      ctx.lineWidth = 1.3 * Math.min(2, Math.max(0.6, sizeMult));
      ctx.beginPath();
      ctx.moveTo(d.x, d.y - effLen);
      ctx.lineTo(d.x, d.y);
      ctx.stroke();
    }
    ctx.globalAlpha = 1;
  }
  draw();
}

// ── Constellations — static dots that slowly form/dissolve connecting lines ──
function _initConstellations() {
  const surface = _bgCanvas('constellations-canvas');
  if (!surface) return;
  const { canvas, ctx } = surface;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  let W, H;
  const STAR_COUNT = 50;
  const CONNECT_DIST = 120;
  let stars = [];

  function resize() {
    W = window.innerWidth; H = window.innerHeight;
    canvas.width = W * dpr; canvas.height = H * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    if (stars.length === 0) initStars();
  }

  function initStars() {
    stars = [];
    for (let i = 0; i < STAR_COUNT; i++) {
      stars.push({
        x: Math.random() * W, y: Math.random() * H,
        vx: (Math.random() - 0.5) * 0.15,
        vy: (Math.random() - 0.5) * 0.15,
        r: 0.8 + Math.random() * 0.8,
        phase: Math.random() * Math.PI * 2,
      });
    }
  }

  resize();
  const _onResize = () => { resize(); initStars(); };
  window.addEventListener('resize', _onResize);

  function getColor() {
    const s = getComputedStyle(document.documentElement);
    return s.getPropertyValue('--bg-effect-color').trim() || s.getPropertyValue('--fg').trim() || '#9cdef2';
  }

  let t = 0;
  function draw() {
    if (!document.body.classList.contains('bg-pattern-constellations')) {
      window.removeEventListener('resize', _onResize);
      canvas.remove();
      return;
    }
    requestAnimationFrame(draw);
    t += 0.01;
    ctx.clearRect(0, 0, W, H);
    const c = getColor();

    // Move stars gently
    for (const s of stars) {
      s.x += s.vx; s.y += s.vy;
      if (s.x < 0) s.x = W; if (s.x > W) s.x = 0;
      if (s.y < 0) s.y = H; if (s.y > H) s.y = 0;
    }

    // Draw connections
    ctx.strokeStyle = c;
    ctx.lineWidth = 0.5;
    for (let i = 0; i < stars.length; i++) {
      for (let j = i + 1; j < stars.length; j++) {
        const dx = stars[i].x - stars[j].x;
        const dy = stars[i].y - stars[j].y;
        const dist = Math.sqrt(dx * dx + dy * dy);
        if (dist < CONNECT_DIST) {
          ctx.globalAlpha = (1 - dist / CONNECT_DIST) * 0.15;
          ctx.beginPath();
          ctx.moveTo(stars[i].x, stars[i].y);
          ctx.lineTo(stars[j].x, stars[j].y);
          ctx.stroke();
        }
      }
    }

    // Draw stars with subtle twinkle
    ctx.fillStyle = c;
    for (const s of stars) {
      const twinkle = 0.5 + 0.5 * Math.sin(t * 2 + s.phase);
      ctx.globalAlpha = 0.15 + twinkle * 0.25;
      ctx.beginPath();
      ctx.arc(s.x, s.y, s.r, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.globalAlpha = 1;
  }
  draw();
}

// ── Noise helper for Perlin effects ──
function _bgNoise2d(x, y) { const n = Math.sin(x * 12.9898 + y * 78.233) * 43758.5453; return n - Math.floor(n); }
function _bgSmoothNoise(x, y) {
  const ix = Math.floor(x), iy = Math.floor(y), fx = x - ix, fy = y - iy;
  const a = _bgNoise2d(ix, iy), b = _bgNoise2d(ix + 1, iy), cc = _bgNoise2d(ix, iy + 1), d = _bgNoise2d(ix + 1, iy + 1);
  const ux = fx * fx * (3 - 2 * fx), uy = fy * fy * (3 - 2 * fy);
  return a + (b - a) * ux + (cc - a) * uy + (a - b - cc + d) * ux * uy;
}

// ── Perlin Flow — colored particle streams ──
function _initPerlinFlow() {
  const surface = _bgCanvas('perlin-flow-canvas');
  if (!surface) return;
  const { canvas, ctx } = surface;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  let W, H, t = 0;
  const particles = [];
  function resize() {
    W = window.innerWidth; H = window.innerHeight;
    canvas.width = W * dpr; canvas.height = H * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    if (particles.length === 0) for (let i = 0; i < 200; i++) particles.push({ x: Math.random() * W, y: Math.random() * H, life: Math.random() });
  }
  resize();
  const _onResize = () => resize();
  window.addEventListener('resize', _onResize);
  function getColor() { const s = getComputedStyle(document.documentElement); return s.getPropertyValue('--bg-effect-color').trim() || s.getPropertyValue('--fg').trim() || '#9cdef2'; }
  function getBg() { return getComputedStyle(document.documentElement).getPropertyValue('--bg').trim() || '#06080e'; }
  let _cachedBg = '', _fadeStyle = '';
  function getFade() {
    const bg = getBg();
    if (bg !== _cachedBg) {
      _cachedBg = bg;
      // Parse hex to rgb for rgba fade
      const { r, g, b } = hexToRgb(bg) || { r: 0, g: 0, b: 0 };
      _fadeStyle = `rgba(${r},${g},${b},0.02)`;
    }
    return _fadeStyle;
  }
  function draw() {
    if (!document.body.classList.contains('bg-pattern-perlin-flow')) { window.removeEventListener('resize', _onResize); canvas.remove(); return; }
    requestAnimationFrame(draw);
    ctx.fillStyle = getFade();
    ctx.fillRect(0, 0, W, H);
    const c = getColor();
    particles.forEach(p => {
      const n = _bgSmoothNoise(p.x * 0.004 + t * 0.0008, p.y * 0.004 + 100);
      const angle = n * Math.PI * 6;
      const speed = 1 + _bgSmoothNoise(p.x * 0.003, p.y * 0.003 + 50) * 1.5;
      p.x += Math.cos(angle) * speed; p.y += Math.sin(angle) * speed; p.life -= 0.001;
      if (p.life <= 0 || p.x < 0 || p.x > W || p.y < 0 || p.y > H) { p.x = Math.random() * W; p.y = Math.random() * H; p.life = 1; }
      ctx.beginPath(); ctx.arc(p.x, p.y, 1, 0, Math.PI * 2);
      ctx.fillStyle = c; ctx.globalAlpha = p.life * 0.15; ctx.fill();
    });
    ctx.globalAlpha = 1;
    t++;
  }
  draw();
}

// ── Petals — gentle falling flower petals ──
function _initPetals() {
  const surface = _bgCanvas('petals-canvas');
  if (!surface) return;
  const { canvas, ctx } = surface;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  let W, H;
  const petals = [];
  function makePetal() {
    return {
      x: Math.random() * W, y: -10 - Math.random() * 40,
      size: 3 + Math.random() * 5, rot: Math.random() * Math.PI * 2,
      vr: (Math.random() - 0.5) * 0.03, vy: 0.3 + Math.random() * 0.6,
      drift: Math.random() * Math.PI * 2, driftSpeed: 0.008 + Math.random() * 0.012,
      wobble: 0.3 + Math.random() * 0.8
    };
  }
  function resize() {
    W = window.innerWidth; H = window.innerHeight;
    canvas.width = W * dpr; canvas.height = H * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    if (petals.length === 0) for (let i = 0; i < 30; i++) { const p = makePetal(); p.y = Math.random() * H; petals.push(p); }
  }
  resize();
  const _onResize = () => resize();
  window.addEventListener('resize', _onResize);
  function getColor() { const s = getComputedStyle(document.documentElement); return s.getPropertyValue('--bg-effect-color').trim() || s.getPropertyValue('--fg').trim() || '#9cdef2'; }
  function draw() {
    if (!document.body.classList.contains('bg-pattern-petals')) { window.removeEventListener('resize', _onResize); canvas.remove(); return; }
    requestAnimationFrame(draw);
    ctx.clearRect(0, 0, W, H);
    const c = getColor();
    const sz = _getEffectSize();
    petals.forEach(p => {
      p.y += p.vy; p.rot += p.vr; p.drift += p.driftSpeed;
      p.x += Math.sin(p.drift) * p.wobble;
      if (p.y > H + 15) Object.assign(p, makePetal());
      ctx.save(); ctx.translate(p.x, p.y); ctx.rotate(p.rot);
      ctx.globalAlpha = 0.2;
      // petal shape — two overlapping ellipses
      ctx.fillStyle = c;
      ctx.beginPath(); ctx.ellipse(-p.size * 0.2 * sz, 0, p.size * 0.6 * sz, p.size * 0.3 * sz, 0.3, 0, Math.PI * 2); ctx.fill();
      ctx.globalAlpha = 0.15;
      ctx.beginPath(); ctx.ellipse(p.size * 0.2 * sz, 0, p.size * 0.6 * sz, p.size * 0.3 * sz, -0.3, 0, Math.PI * 2); ctx.fill();
      ctx.restore();
    });
    ctx.globalAlpha = 1;
  }
  draw();
}

// ── Sparkles — twinkling star-shaped sparkles ──
function _initSparkles() {
  const surface = _bgCanvas('sparkles-canvas');
  if (!surface) return;
  const { canvas, ctx } = surface;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  let W, H;
  const sparkles = [];
  function makeSpark() {
    return { x: Math.random() * W, y: Math.random() * H, size: 2 + Math.random() * 5, phase: Math.random() * Math.PI * 2, speed: 0.015 + Math.random() * 0.03, life: 0.5 + Math.random() * 0.5 };
  }
  function resize() {
    W = window.innerWidth; H = window.innerHeight;
    canvas.width = W * dpr; canvas.height = H * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    if (sparkles.length === 0) for (let i = 0; i < 35; i++) sparkles.push(makeSpark());
  }
  resize();
  const _onResize = () => resize();
  window.addEventListener('resize', _onResize);
  function getColor() { const s = getComputedStyle(document.documentElement); return s.getPropertyValue('--bg-effect-color').trim() || s.getPropertyValue('--fg').trim() || '#9cdef2'; }
  function drawStar(x, y, r, c, alpha) {
    ctx.save(); ctx.translate(x, y); ctx.fillStyle = c; ctx.globalAlpha = alpha;
    // 4-point star
    ctx.beginPath();
    ctx.moveTo(0, -r); ctx.quadraticCurveTo(r * 0.15, -r * 0.15, r, 0);
    ctx.quadraticCurveTo(r * 0.15, r * 0.15, 0, r);
    ctx.quadraticCurveTo(-r * 0.15, r * 0.15, -r, 0);
    ctx.quadraticCurveTo(-r * 0.15, -r * 0.15, 0, -r);
    ctx.fill();
    ctx.restore();
  }
  function draw() {
    if (!document.body.classList.contains('bg-pattern-sparkles')) { window.removeEventListener('resize', _onResize); canvas.remove(); return; }
    requestAnimationFrame(draw);
    ctx.clearRect(0, 0, W, H);
    const c = getColor();
    const sizeMult = _getEffectSize();
    sparkles.forEach(s => {
      s.phase += s.speed;
      const twinkle = Math.sin(s.phase);
      const alpha = Math.max(0, twinkle) * 0.25 * s.life;
      const scale = 0.5 + Math.max(0, twinkle) * 0.5;
      if (alpha > 0.01) drawStar(s.x, s.y, s.size * scale * sizeMult, c, alpha);
      // respawn when cycle completes
      if (s.phase > Math.PI * 6) Object.assign(s, makeSpark());
    });
    ctx.globalAlpha = 1;
  }
  draw();
}

// ── Embers — warm particles rising with glow and occasional spark bursts ──
function _initEmbers() {
  const surface = _bgCanvas('embers-canvas');
  if (!surface) return;
  const { canvas, ctx } = surface;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  let W, H;
  const embers = [];
  function makeEmber() {
    return {
      x: Math.random() * W,
      y: H + Math.random() * 40,
      vx: (Math.random() - 0.5) * 0.3,
      vy: -0.3 - Math.random() * 0.8,
      r: 0.3 + Math.random() * 0.6,
      life: 0,
      maxLife: 220 + Math.random() * 220,
      wobble: Math.random() * Math.PI * 2,
      spark: false,
    };
  }
  function resize() {
    W = window.innerWidth; H = window.innerHeight;
    canvas.width = W * dpr; canvas.height = H * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    if (embers.length === 0) {
      for (let i = 0; i < 60; i++) { const e = makeEmber(); e.y = Math.random() * H; e.life = Math.random() * e.maxLife; embers.push(e); }
    }
  }
  resize();
  const _onResize = () => resize();
  window.addEventListener('resize', _onResize);
  function getColor() {
    const s = getComputedStyle(document.documentElement);
    return s.getPropertyValue('--bg-effect-color').trim() || s.getPropertyValue('--fg').trim() || '#c9a95a';
  }
  function rgba(hex, a) {
    const { r, g, b } = hexToRgb(hex) || { r: 0, g: 0, b: 0 };
    return `rgba(${r},${g},${b},${a})`;
  }
  function draw() {
    if (!document.body.classList.contains('bg-pattern-embers')) {
      window.removeEventListener('resize', _onResize);
      canvas.remove();
      return;
    }
    requestAnimationFrame(draw);
    // Fade previous frame (destination-out keeps canvas transparent where no embers)
    ctx.globalCompositeOperation = 'destination-out';
    ctx.fillStyle = 'rgba(0,0,0,0.18)';
    ctx.fillRect(0, 0, W, H);
    ctx.globalCompositeOperation = 'lighter';
    const color = getColor();
    for (let i = embers.length - 1; i >= 0; i--) {
      const e = embers[i];
      e.wobble += 0.03;
      e.x += e.vx + Math.sin(e.wobble) * 0.5;
      e.y += e.vy;
      e.life++;
      if (e.life > e.maxLife || e.y < -20) {
        embers.splice(i, 1);
        if (embers.length < 70) embers.push(makeEmber());
        continue;
      }
      if (!e.spark && Math.random() < 0.003) e.spark = true;
      const lifeRatio = e.life / e.maxLife;
      const fade = Math.min(1, Math.min(lifeRatio * 4, (1 - lifeRatio) * 3));
      const sz = _getEffectSize();
      const r = e.r * (e.spark ? 2.4 : 1) * sz;
      const a = (e.spark ? 0.9 : 0.55) * fade;
      const g = ctx.createRadialGradient(e.x, e.y, 0, e.x, e.y, r * 4);
      g.addColorStop(0, rgba(color, a));
      g.addColorStop(0.4, rgba(color, a * 0.3));
      g.addColorStop(1, rgba(color, 0));
      ctx.fillStyle = g;
      ctx.fillRect(e.x - r * 4, e.y - r * 4, r * 8, r * 8);
      ctx.fillStyle = rgba('#ffffff', a * 0.6);
      ctx.beginPath();
      ctx.arc(e.x, e.y, r * 0.5, 0, Math.PI * 2);
      ctx.fill();
      e.spark = false;
    }
    if (Math.random() < 0.015) {
      const bx = Math.random() * W;
      for (let i = 0; i < 5; i++) {
        const e = makeEmber();
        e.x = bx + (Math.random() - 0.5) * 40;
        e.y = H - 10;
        e.vy *= 1.5;
        embers.push(e);
      }
    }
    ctx.globalCompositeOperation = 'source-over';
  }
  draw();
}

// ── ASCII — per-theme ASCII art, drifting slowly (`P9-16`) ──
//
// The owner, unprompted, twice: *"possibly even ASCII art subtle in the
// background for the entire platform depending on the theme selected."*
// (`D-2026-08-26-03`). The ninth pattern, on the machinery the eight use: a
// `bg-pattern-ascii` class, a `_bgCanvas`, `--bg-effect-color` for the ink,
// `--bg-effect-size` for the type, and `--bg-effect-intensity` as the canvas's
// opacity (`style.css`). The art depends on the theme showing — `terminal`
// is a shell, `ume` is blossom — and a theme with no art of its own (a custom
// one, `dark`) gets a scatter of plain marks.
//
// Subtle by construction: sparse (about one cell in three holds a piece), low
// alpha, and the only motion is a slow upward drift and a breathing alpha.
// Under reduced motion it draws one frame and stops (`_STILL_FRAME_PATTERNS`),
// so the art stays and nothing moves.
const _ASCII_ART = {
  marks:   ['.', '+', '*', "'", 'o', '. .', '+ .'],
  shell:   ['$ _', '>_', '[ ok ]', '0x1f', '~/', '&&', '#!', '01 10', '|>', 'cd ..'],
  circuit: ['<//>', '[::]', '0xFF', '|=|', '>>', '{ }', '-+-'],
  blossom: [' @ ', '{@}', '(*)', ' .@. ', ',@,', "'*'", ['  _  ', ' (@) ', '  |  ']],
  pines:   ['/\\', ['  /\\  ', ' /  \\ ', '  ||  '], '^', ['/\\/\\'], ' | '],
  tide:    ['~', '~ ~', '><>', '<><', '~~~', ['  ><>', '~ ~ ~']],
  stars:   ['.', '*', '+', "'", '.  *', '  .  '],
  grid:    ['_|_', '/\\', '___', '=', '-|-', '[ ]'],
  page:    ['--', '__', '...', ';', '" "', '- -'],
};
const _ASCII_THEME_ART = {
  codehost: 'shell', gpt: 'shell', claude: 'shell',
  guild: 'grid', video: 'grid',
  ume: 'blossom', cute: 'blossom', lavender: 'blossom', channel: 'blossom',
  forest: 'pines', grove: 'pines', mintchat: 'pines',
  ocean: 'tide',
  midnight: 'stars', organs: 'stars',
  paper: 'page', notebook: 'page', light: 'page', copper: 'page',
};

/** `P9-16`. The pieces of art for `themeName`, each an array of lines. */
export function asciiArtFor(themeName) {
  const family = _ASCII_THEME_ART[String(themeName || '')] || 'marks';
  return _ASCII_ART[family].map(piece => (Array.isArray(piece) ? piece : [piece]));
}

function _initAscii({ still = false } = {}) {
  const surface = _bgCanvas('ascii-canvas');
  if (!surface) return;
  const { canvas, ctx } = surface;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const art = asciiArtFor(_bgThemeName);
  let W, H, cell, pieces = [], drift = 0;

  function layout() {
    W = window.innerWidth; H = window.innerHeight;
    canvas.width = W * dpr; canvas.height = H * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    cell = Math.max(48, 110 * _getEffectSize());
    pieces = [];
    // One extra row, so the drift scrolls new art in rather than a gap.
    for (let y = 0; y < H + cell; y += cell) {
      for (let x = 0; x < W; x += cell) {
        if (Math.random() > 0.34) continue;
        pieces.push({
          lines: art[Math.floor(Math.random() * art.length)],
          x: x + Math.random() * cell * 0.6,
          y: y + Math.random() * cell * 0.6,
          alpha: 0.10 + Math.random() * 0.10,
          phase: Math.random() * Math.PI * 2,
        });
      }
    }
  }
  function getColor() { const s = getComputedStyle(document.documentElement); return s.getPropertyValue('--bg-effect-color').trim() || s.getPropertyValue('--fg').trim() || '#9cdef2'; }
  function frame() {
    ctx.clearRect(0, 0, W, H);
    const size = Math.round(12 * _getEffectSize());
    ctx.font = `${size}px ui-monospace, 'Fira Code', monospace`;
    ctx.textBaseline = 'top';
    ctx.fillStyle = getColor();
    const span = H + cell;
    for (const piece of pieces) {
      const y = ((piece.y - drift) % span + span) % span - cell;
      const breathe = still ? 1 : 0.75 + 0.25 * Math.sin(piece.phase);
      ctx.globalAlpha = piece.alpha * breathe;
      piece.lines.forEach((line, i) => ctx.fillText(line, piece.x, y + i * size * 1.2));
    }
    ctx.globalAlpha = 1;
  }
  const gone = () => !document.body.classList.contains('bg-pattern-ascii');
  const _onResize = () => {
    if (gone()) { window.removeEventListener('resize', _onResize); canvas.remove(); return; }
    layout(); frame();
  };
  layout();
  window.addEventListener('resize', _onResize);

  if (still) {
    // Reduced motion: the art, once, and nothing after it but a repaint when
    // the editor changes its colour or size.
    frame();
    _bgStillRedraw = () => { if (gone()) { _bgStillRedraw = null; return; } layout(); frame(); };
    return;
  }
  function draw() {
    if (gone()) { window.removeEventListener('resize', _onResize); canvas.remove(); return; }
    requestAnimationFrame(draw);
    drift += 0.12;
    for (const piece of pieces) piece.phase += 0.01;
    frame();
  }
  draw();
}

const themeModule = { initThemeUI, closePopup, makeDraggable,
                       THEMES, applyColors, applyFontDensity, applyBgPattern,
                       applyBgEffectColor, applyBgEffectIntensity, applyBgEffectSize,
                       applyFrostedGlass, applyFinish, defaultFinishFor, defaultThemeName,
                       save, getSaved, saveCustomTheme, deleteCustomTheme,
                       getCustomThemes };

export default themeModule;

// Init on DOM ready, with server-side sync fallback
async function _initWithSync() {
  // If no local theme, try loading from server (cross-device sync)
  if (!getSaved()) {
    const serverTheme = await _loadFromServer();
    if (serverTheme && serverTheme.colors) {
      if (serverTheme.name === 'sakura') serverTheme.name = 'ume';
      if (RETIRED_THEMES.has(serverTheme.name)) { serverTheme.name = 'dark'; serverTheme.colors = THEMES.dark; }
      Storage.setJSON(LS_KEY, serverTheme);
      applyColors(serverTheme.colors);
    }
  }
  // Also sync custom themes from server
  try {
    const res = await fetch('/api/prefs/custom-themes', { credentials: 'same-origin' });
    const data = await res.json();
    if (data.value && typeof data.value === 'object') {
      const local = _loadCustomThemes();
      // Merge: server themes fill in missing local ones
      let changed = false;
      for (const [name, colors] of Object.entries(data.value)) {
        if (!local[name]) { local[name] = colors; changed = true; }
      }
      if (changed) _saveCustomThemes(local);
    }
  } catch (e) { console.warn('Custom theme server sync failed:', e); }
  initThemeUI();
  // Nobody has picked a theme yet: the default follows the system's light or
  // dark mode, and keeps following it until a theme is picked.
  try {
    const mq = window.matchMedia && window.matchMedia('(prefers-color-scheme: light)');
    if (mq && mq.addEventListener) mq.addEventListener('change', () => { if (!getSaved()) initThemeUI(); });
  } catch (_) { /* no media queries: the dark default stays */ }
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', () => _initWithSync());
} else {
  _initWithSync();
}
