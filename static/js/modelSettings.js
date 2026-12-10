// SPDX-License-Identifier: AGPL-3.0-or-later
// `B2476`. An admin's generation settings for one model: the line that says
// what they are, and the form's two boxes read into what the server takes.
// The server validates again (`src/model_settings.py`); this only keeps a typo
// from making a round trip.

export const MODEL_SETTING_RANGES = Object.freeze({
  temperature: Object.freeze({ min: 0, max: 2, label: 'Temperature' }),
  top_p: Object.freeze({ min: 0, max: 1, label: 'Top-p' }),
  // `B2477`. The window the server holds for this model, in tokens.
  context_window: Object.freeze({ min: 512, max: 10000000, label: 'Context window', whole: true }),
});

function _fmt(n) {
  return String(Math.round(Number(n) * 1000) / 1000);
}

/** `B2478`. What the admin set, as "temperature 0.6, top-p 0.95, context
 *  32,768", or `''` when nothing is set. Shared by the admin's row, the chat's
 *  context panel and the compare panes, so all three say it the same way. */
export function describeModelSettings(settings) {
  const s = settings && typeof settings === 'object' ? settings : {};
  const parts = [];
  if (typeof s.temperature === 'number') parts.push(`temperature ${_fmt(s.temperature)}`);
  if (typeof s.top_p === 'number') parts.push(`top-p ${_fmt(s.top_p)}`);
  if (typeof s.context_window === 'number') parts.push(`context ${Number(s.context_window).toLocaleString('en-US')}`);
  return parts.join(', ');
}

/** One line for a model's row: "Model defaults", or what the admin set. */
export function summarizeModelSettings(settings) {
  const text = describeModelSettings(settings);
  return text ? `Set: ${text}` : 'Model defaults';
}

/**
 * The two boxes as the PATCH's entry for one model. An empty box is not set.
 * Returns `{ entry }`, or `{ error }` naming the box that is wrong.
 */
export function readModelSettingsForm(values) {
  const entry = {};
  for (const [field, range] of Object.entries(MODEL_SETTING_RANGES)) {
    const raw = String((values || {})[field] ?? '').trim();
    if (!raw) continue;
    const n = Number(raw);
    if (!Number.isFinite(n)) return { error: `${range.label} must be a number.` };
    if (range.whole && !Number.isInteger(n)) return { error: `${range.label} must be a whole number.` };
    if (n < range.min || n > range.max) {
      const fmt = (v) => (range.whole ? v.toLocaleString('en-US') : String(v));
      return { error: `${range.label} must be between ${fmt(range.min)} and ${fmt(range.max)}.` };
    }
    if (field === 'top_p' && n === 0) return { error: 'Top-p must be above 0.' };
    entry[field] = n;
  }
  return { entry };
}
