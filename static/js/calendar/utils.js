// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/calendar/utils.js
//
// Pure constants + zero-state helpers for the calendar UI.
// No DOM, no fetch, no global mutable state — safe to import anywhere.

export const WEEKDAYS     = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
export const WEEKDAYS_SUN = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];


export const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June',
  'July', 'August', 'September', 'October', 'November', 'December'];

export const MON_SHORT = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

export const CAL_PALETTE = [
  'var(--accent)', '#5b8abf', '#bf6b5b', '#5bbf7a', '#bf9a5b',
  '#9a5bbf', '#5bbfb8', '#bf8a5b', '#7070c0', '#bf5b8a',
];

export const CAL_COLORS = [
  { name: 'default', hex: '' },
  // Pale/pastel palette — softer event tints.
  { name: 'red',     hex: '#f0b5ba' },
  { name: 'orange',  hex: '#e8ccb2' },
  { name: 'yellow',  hex: '#f2dfbd' },
  { name: 'green',   hex: '#cce0bc' },
  { name: 'blue',    hex: '#b0d7f7' },
  { name: 'purple',  hex: '#e2bcee' },
  { name: 'teal',    hex: '#abdbe0' },
  { name: 'pink',    hex: '#f0b5cc' },
  // Custom — mirrors the notes color picker. Clicking opens a file picker
  // and the chosen image URL is stored as a `bg:<url>` sentinel.
  { name: 'custom',  hex: 'custom' },
];

export const _CAL_CUSTOM_GRADIENT = 'conic-gradient(from 0deg, #e06c75, #d19a66, #e5c07b, #98c379, #61afef, #c678dd, #e06c75)';

// Per-event-type accent palette. Used by the colored dots in month/year
// grids and the chip stripe behind agenda rows.
export const _TYPE_PALETTE = {
  '!':      '#e5a33a',  // important — amber, less harsh than red
  work:     '#5b8abf',
  personal: '#a07ae0',
  health:   '#e06c75',
  travel:   '#e5a33a',
  meal:     '#d8b974',
  social:   '#82c882',
  admin:    '#888888',
  other:    '#6b9cb5',
  untagged: '#555',
};

// SVG icon literals reused across the calendar UI.
export const _trashIcon = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/></svg>';
export const _moreIcon  = '<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><circle cx="12" cy="5" r="2"/><circle cx="12" cy="12" r="2"/><circle cx="12" cy="19" r="2"/></svg>';
export const _bellIcon  = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/></svg>';

// ── background CSS helpers ──

export function _isCalBgImage(c) {
  return typeof c === 'string' && c.startsWith('bg:');
}

export function _calBgImageUrl(c) {
  return _isCalBgImage(c) ? c.slice(3) : '';
}

// A calendar's or an event's colour as a CSS colour, or '' when it is anything
// else. The value is whatever was stored (the API and the assistant write it
// too) and goes into `style="…"`, where another declaration, or the end of the
// attribute, would be markup. So each form is read whole: a function's numbers,
// a mix's colours and a variable's fallback, and nothing else has parentheses.
const _PLAIN_COLOR = /^(?:#[0-9a-f]{3,8}|[a-z]+|(?:(?:rgb|hsl)a?|hwb|(?:ok)?(?:lab|lch))\((?:[\d\s.,%/+-]|deg|g?rad|turn|none)+\))$/i;
const _MIX_SPACE = /^in\s+[a-z\d-]+(?:\s+(?:shorter|longer|increasing|decreasing)\s+hue)?$/i;

/** What a function was given, split at the commas that are its own. */
function _cssArgs(inner) {
  const args = [''];
  let depth = 0;
  for (const ch of inner) {
    if (ch === '(') depth += 1;
    else if (ch === ')') depth -= 1;
    if (ch === ',' && depth === 0) args.push('');
    else args[args.length - 1] += ch;
  }
  return args.map((a) => a.trim());
}

function _isCssColor(v) {
  if (_PLAIN_COLOR.test(v)) return true;
  const fn = /^(var|color-mix)\((.*)\)$/i.exec(v);
  if (!fn) return false;
  const [first, ...rest] = _cssArgs(fn[2]);
  if (fn[1].toLowerCase() === 'var') {
    return /^--[\w-]+$/.test(first) && (!rest.length || (rest.length === 1 && _isCssColor(rest[0])));
  }
  return _MIX_SPACE.test(first) && rest.length === 2
    && rest.every((c) => _isCssColor(c.replace(/^[\d.]+%\s+|\s+[\d.]+%$/, '')));
}

export function _cssColor(c) {
  const v = typeof c === 'string' ? c.trim() : '';
  return v.length <= 200 && _isCssColor(v) ? v : '';
}

// Escape a value for safe embedding inside a single-quoted CSS `url('...')`.
// Backslashes MUST be escaped first: otherwise a trailing/embedded `\` in the
// (CalDAV-syncable, untrusted) bg-image URL would escape the closing quote we
// add for `'` and let the value break out of the string (CodeQL
// js/incomplete-sanitization). `"` is percent-encoded for good measure.
export function _cssUrlEscape(s) {
  return String(s == null ? '' : s)
    .replace(/\\/g, '\\\\')
    .replace(/'/g, "\\'")
    .replace(/"/g, '%22');
}

// Returns a value safe to drop into `style="background:..."`. Falls back to
// the calendar default for bg-image events in spots where an image would be
// too small to render usefully (small grid dots, multi-day bars).
export function _calBgCss(c, fallback) {
  if (_isCalBgImage(c)) {
    const u = _calBgImageUrl(c);
    return u ? `center/cover no-repeat url('${_cssUrlEscape(u)}')` : (fallback || 'var(--accent)');
  }
  return _cssColor(c) || fallback || 'var(--accent)';
}

function _hexToRgb(c) {
  if (typeof c !== 'string') return null;
  const m = c.trim().match(/^#([0-9a-f]{3}|[0-9a-f]{6})$/i);
  if (!m) return null;
  const hex = m[1].length === 3
    ? m[1].split('').map(ch => ch + ch).join('')
    : m[1];
  return {
    r: parseInt(hex.slice(0, 2), 16),
    g: parseInt(hex.slice(2, 4), 16),
    b: parseInt(hex.slice(4, 6), 16),
  };
}

function _relativeLuminance({ r, g, b }) {
  return [r, g, b].map(v => {
    const c = v / 255;
    return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
  }).reduce((sum, c, i) => sum + c * [0.2126, 0.7152, 0.0722][i], 0);
}

function _contrastRatio(a, b) {
  const light = Math.max(a, b);
  const dark = Math.min(a, b);
  return (light + 0.05) / (dark + 0.05);
}

export function _calReadableTextColor(bg) {
  const rgb = _hexToRgb(bg);
  if (!rgb) return 'var(--fg)';
  const lum = _relativeLuminance(rgb);
  const white = _contrastRatio(lum, 1);
  const ink = _contrastRatio(lum, 0.006);
  return ink >= white ? '#111820' : '#ffffff';
}

// ── date helpers ──

// `YYYY-MM-DD` string from a Date.
export function _ds(d) {
  return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
}

export function _addDays(dateStr, n) {
  if (typeof dateStr !== 'string' || !dateStr) return '';
  const d = new Date(dateStr + 'T00:00:00');
  if (isNaN(d)) return '';
  d.setDate(d.getDate() + n);
  return _ds(d);
}

export function _shiftDT(iso, days) {
  if (typeof iso !== 'string' || !iso) return '';
  const d = new Date(iso);
  if (isNaN(d)) return '';
  d.setDate(d.getDate() + days);
  // A time with a zone is a moment: written with the date of the person's own
  // day and the clock of another, an evening west of UTC did not move.
  if (/T.*(?:Z|[+-]\d\d:?\d\d)$/.test(iso)) return d.toISOString().replace('.000Z', 'Z');
  return _ds(d) + (iso.length > 10 ? 'T' + iso.slice(11) : '');
}

// What the event form says of when an event is. A form opened on an event and
// saved with these untouched says nothing, so the event keeps its own times and
// zone. The offset is the one of that day, which half the year isn't today's.
export function whenFields(now, was) {
  if (was && ['date', 'dateEnd', 'start', 'end', 'allDay'].every(k => now[k] === was[k])) return {};
  const at = (day, time) => `${day}T${time}:00${_tzOffset(new Date(`${day}T${time}:00`))}`;
  return {
    dtstart: now.allDay ? now.date : at(now.date, now.start),
    dtend: now.allDay ? now.dateEnd : at(now.dateEnd, now.end),
    all_day: now.allDay,
  };
}

// The user's UTC offset at a moment (now, unless one is given) as `±HH:MM`. Used to stamp event payloads so
// the backend can interpret naive datetimes in the user's tz.
export function _tzOffset(at = new Date()) {
  const o = -at.getTimezoneOffset();
  const sign = o >= 0 ? '+' : '-';
  const h = String(Math.floor(Math.abs(o) / 60)).padStart(2, '0');
  const m = String(Math.abs(o) % 60).padStart(2, '0');
  return `${sign}${h}:${m}`;
}

// For naive datetimes (no tz suffix), display the date portion as written —
// TimeTree and many sync tools store "local time" without an offset, so
// re-interpreting them via the user's tz would shift days.
//
// For tz-aware ISO (`Z` or `±HH:MM`), parse as an absolute instant and
// bucket by the USER's local date. Without this an event at
// "2026-05-13T22:00:00Z" (07:00 May 14 JST) would render on May 13.
export function _localDateOf(isoStr) {
  if (typeof isoStr !== 'string' || !isoStr) return '';
  if (isoStr.length === 10) return isoStr;
  if (/[Zz]$|[+\-]\d{2}:?\d{2}$/.test(isoStr)) {
    const d = new Date(isoStr);
    if (!isNaN(d)) {
      const y  = d.getFullYear();
      const m  = String(d.getMonth() + 1).padStart(2, '0');
      const dd = String(d.getDate()).padStart(2, '0');
      return `${y}-${m}-${dd}`;
    }
  }
  return isoStr.slice(0, 10);
}

// `B1906`. The uid suffix the server gives a series' first occurrence
// (`_expand_rrule` in routes/calendar_routes.py): `YYYY-MM-DD` for an all-day
// series, `YYYY-MM-DDTHH:MM` for a timed one, in the frame its start is stored
// in. A start that carries `Z` or an offset is stored as a UTC instant, so it
// is keyed in UTC; a floating one is keyed by the wall time as written. '' when
// the row has no start to key.
export function _firstOccurrenceKey(ev) {
  const start = typeof ev?.dtstart === 'string' ? ev.dtstart.trim() : '';
  if (!/^\d{4}-\d{2}-\d{2}/.test(start)) return '';
  if (ev.all_day) return start.slice(0, 10);
  if (/[Zz]$|[+\-]\d{2}:?\d{2}$/.test(start)) {
    const d = new Date(start);
    return isNaN(d) ? '' : d.toISOString().slice(0, 16);
  }
  return /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(start) ? start.slice(0, 16) : '';
}

// `B2953`. The repeat rules the event form has a name for. A rule from another
// calendar app is seldom one of them ("weekly on Tuesday"); the form showed
// "Does not repeat" for it, and saving a new title ended the series.
const _NAMED_RULES = ['', 'FREQ=DAILY', 'FREQ=WEEKLY', 'FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR', 'FREQ=MONTHLY', 'FREQ=YEARLY'];

export function ownRuleOption(rrule, esc) {
  return _NAMED_RULES.includes(rrule || '') ? ''
    : `<option value="${esc(rrule)}" selected>As it repeats now</option>`;
}
