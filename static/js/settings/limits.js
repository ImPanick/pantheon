// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/settings/limits.js — the Limits card in Settings → System.
//
// `B2511`, re-opening `P12-07` (`D-2026-10-17-02` §5 deferred it "until a
// second account exists"; one does). Every key in `src.settings.LIMIT_RANGES`
// — the upload byte caps, the upload pace, the sign-in throttles, the
// character budgets of a message — had a write path (`POST /api/auth/settings`,
// which clamps) and no control anywhere in `static/`.
//
// What a row shows comes from `GET /api/auth/settings/limit-sources`
// (`src/limit_panel.py`): the stored value, the number in force now, the layer
// that decided it, the floor and ceiling. Nothing here restates a default or a
// bound (`Law 7`); the page asks.
//
// Three rules the card keeps:
//
//   * **Blank, or "Use default", stores `null`.** That hands the number back to
//     the deploy's environment variable or the built-in default — different
//     from typing the default's number, which pins it (`setting_is_explicit`).
//   * **Nothing here reaches 0.** A cap of zero rejects every upload while
//     reading as a configured limit (`FORBIDDEN.md` Part 2). Zero or less is
//     refused before it is sent; anything else is sent and the server's clamp
//     is read back and said out loud.
//   * **Sizes are typed in MB**, 1 MB = 1,048,576 bytes — the convention the
//     codebase's own comments use — and stored in bytes. A stored size that is
//     not a whole MB shows with decimals rather than being rounded away.
//
// No imports: `settings.js` hands over the fetch, the save and its error
// sentence, so this module can be driven under node with a recording stand-in.

export const BYTES_PER_MB = 1048576;

function _num(n) {
  return Number(n).toLocaleString();
}

/** A number in a unit, in words: `25 MB`, `24,000 characters`, `60 seconds`. */
export function formatLimit(value, unit) {
  if (value === null || value === undefined) return '';
  const n = Number(value);
  if (unit === 'bytes') {
    if (n % BYTES_PER_MB === 0) return _num(n / BYTES_PER_MB) + ' MB';
    if (n >= BYTES_PER_MB) return _num(+(n / BYTES_PER_MB).toFixed(2)) + ' MB';
    if (n % 1024 === 0) return _num(n / 1024) + ' KB';
    return _num(n) + (n === 1 ? ' byte' : ' bytes');
  }
  if (unit === 'chars') return _num(n) + (n === 1 ? ' character' : ' characters');
  if (unit === 'seconds') return _num(n) + (n === 1 ? ' second' : ' seconds');
  return _num(n);
}

/** What the input box holds for a stored value: MB for sizes, else the number. */
export function toInput(value, unit) {
  if (value === null || value === undefined) return '';
  if (unit === 'bytes') return String(+(Number(value) / BYTES_PER_MB).toFixed(6));
  return String(value);
}

/**
 * What a person typed, as the value to store.
 * `{ value: null }` for blank, `{ value: n }` for a number in the stored unit,
 * or `{ error: sentence }` — and zero or less is an error, never a value.
 */
export function fromInput(text, unit) {
  const raw = String(text == null ? '' : text).trim().replace(/,/g, '');
  if (raw === '') return { value: null };
  const n = Number(raw);
  if (!Number.isFinite(n)) {
    return { error: unit === 'bytes' ? 'A size in MB, like 25 or 0.5.' : 'A whole number.' };
  }
  if (n <= 0) return { error: 'A limit of 0 or less would shut this off. Leave it blank to use the default.' };
  if (unit === 'bytes') {
    const bytes = Math.round(n * BYTES_PER_MB);
    if (bytes < 1) return { error: 'That rounds to 0 bytes. Leave it blank to use the default.' };
    return { value: bytes };
  }
  if (!Number.isInteger(n)) return { error: 'A whole number.' };
  return { value: n };
}

function _range(row) {
  return ' Allowed ' + formatLimit(row.min, row.unit) + ' to ' + formatLimit(row.max, row.unit) + '.';
}

/** The one plain line under a row: what is in force, who decided, the range. */
export function describeRow(row, rowsByKey) {
  const now = formatLimit(row.effective, row.unit);
  let line;
  if (row.error && (row.effective === null || row.effective === undefined)) {
    line = 'Can’t tell what is in force: ' + row.error.replace(/\.?$/, '.');
  } else if (row.error) {
    line = (row.env_name ? row.env_name + ' is set but unreadable (' + row.error.replace(/\.$/, '') + '), so '
      : 'The setting could not be read, so ') + 'the built-in default is in force: ' + now + '.';
  } else if (row.source === 'setting') {
    line = 'Set here: ' + now + '.';
    if (row.env_name && row.env_set) line += ' ' + row.env_name + ' is set too; this wins.';
  } else if (row.source === 'env') {
    line = 'Now ' + now + ', from ' + row.env_name + '.';
  } else {
    line = 'Now ' + now + ', the built-in default.';
  }
  if (row.held_to) {
    const total = rowsByKey && rowsByKey[row.held_to];
    line += ' Held to the message total' + (total ? ' (' + formatLimit(total.effective, total.unit) + ')' : '')
      + ', which is smaller.';
  }
  return line + _range(row);
}

function _el(tag, cls) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  return n;
}

function _rowNode(host, placed, key) {
  const input = placed && placed[key];
  if (input) {
    let n = input;
    while (n && n !== host && !(n.getAttribute && n.getAttribute('data-limit-row') === key)) n = n.parentNode;
    if (n && n !== host) return n;
  }
  return host.querySelector('[data-limit-row="' + key + '"]');
}

function _buildRow(row) {
  const wrap = _el('div', 'limit-row');
  wrap.setAttribute('data-limit-row', row.key);
  wrap.style.margin = '0 0 10px';
  const line = _el('div', 'settings-row');
  const label = _el('label', 'settings-label');
  label.setAttribute('for', 'set-limit-' + row.key);
  label.textContent = row.label + (row.unit === 'bytes' ? ', in MB' : '');
  const input = _el('input', 'settings-input');
  input.type = 'number';
  input.id = 'set-limit-' + row.key;
  input.setAttribute('inputmode', row.unit === 'bytes' ? 'decimal' : 'numeric');
  input.style.maxWidth = '120px';
  const clear = _el('button', 'admin-btn-sm');
  clear.type = 'button';
  clear.setAttribute('data-limit-clear', '');
  clear.textContent = 'Use default';
  clear.hidden = true;
  line.appendChild(label);
  line.appendChild(input);
  line.appendChild(clear);
  const sub = _el('div', 'admin-toggle-sub');
  sub.setAttribute('data-limit-line', '');
  sub.style.cssText = 'margin:2px 0 0;font-size:11px;opacity:0.85;line-height:1.4';
  wrap.appendChild(line);
  wrap.appendChild(sub);
  return wrap;
}

function _groupNode(host, group) {
  let node = host.querySelector('[data-limit-group="' + group.id + '"]');
  if (node) return node;
  node = _el('div');
  node.setAttribute('data-limit-group', group.id);
  const heading = _el('div', 'admin-rag-section-label');
  heading.textContent = group.label;
  node.appendChild(heading);
  return node;
}

/**
 * Draw the card into `host` and keep it live.
 *
 * `load()` resolves the route's report or throws (a 403 for a non-admin);
 * `save(body)` posts to `POST /api/auth/settings` and throws a refusal carrying
 * the server's sentence; `notSaved(e)` turns that into the line to show.
 * `placed` maps a key to an input already in the page's markup — the sign-in
 * throttles, which the agent's refusal points to by id.
 */
export async function mountInstanceLimits({ host, msg, placed = {}, load, save, notSaved }) {
  if (!host) return null;
  const say = notSaved || (() => 'Not saved.');
  const state = { rows: {}, nodes: {} };

  function paint(row, rowsByKey) {
    const parts = state.nodes[row.key];
    parts.input.min = row.unit === 'bytes' ? String(1 / BYTES_PER_MB) : String(row.min);
    parts.input.max = row.unit === 'bytes' ? String(row.max / BYTES_PER_MB) : String(row.max);
    parts.input.step = row.unit === 'bytes' ? 'any' : '1';
    parts.input.value = toInput(row.stored, row.unit);
    parts.input.placeholder = row.effective === null || row.effective === undefined
      ? '' : toInput(row.effective, row.unit);
    parts.clear.hidden = row.stored === null || row.stored === undefined;
    parts.line.textContent = describeRow(row, rowsByKey);
    parts.line.style.color = row.error ? 'var(--red)' : '';
  }

  async function render() {
    let report;
    try {
      report = await load();
    } catch (e) {
      // A non-admin gets a 403. Draw nothing rather than a card of empty boxes
      // that reads as a bug — the static sign-in rows included.
      host.hidden = true;
      if (msg) msg.textContent = '';
      return false;
    }
    host.hidden = false;
    const rows = (report && report.rows) || [];
    const byKey = {};
    rows.forEach((r) => { byKey[r.key] = r; });
    const groups = [];
    ((report && report.groups) || []).forEach((group) => {
      const gnode = _groupNode(host, group);
      groups.push(gnode);
      rows.filter((r) => r.group === group.id).forEach((row) => {
        state.rows[row.key] = row;
        if (!state.nodes[row.key]) {
          const wrap = _rowNode(host, placed, row.key) || _buildRow(row);
          if (wrap.parentNode !== gnode) gnode.appendChild(wrap);
          const input = (placed && placed[row.key]) || wrap.querySelector('input');
          state.nodes[row.key] = {
            wrap,
            input,
            clear: wrap.querySelector('[data-limit-clear]'),
            line: wrap.querySelector('[data-limit-line]'),
          };
          bind(row.key);
        }
        paint(row, byKey);
      });
    });
    // Groups in the report's order; the sign-in group is already in the markup
    // and the others are new, so this is what puts Uploads above it.
    host.replaceChildren(...groups);
    return true;
  }

  async function store(key, value, asked) {
    const parts = state.nodes[key];
    const before = state.rows[key];
    const body = {};
    body[key] = value;
    try {
      await save(body);
    } catch (e) {
      parts.input.value = toInput(before.stored, before.unit);
      parts.line.textContent = say(e) + ' Left unchanged.';
      parts.line.style.color = 'var(--red)';
      return;
    }
    await render();
    const after = state.rows[key];
    if (!after) return;
    if (value !== null && after.stored !== null && after.stored !== value) {
      parts.line.textContent += ' (' + asked + ' is outside the range, so it was kept at '
        + formatLimit(after.stored, after.unit) + '.)';
    }
    if (msg) {
      msg.textContent = value === null
        ? '“' + after.label + '” uses the default again.'
        : 'Saved.';
      msg.style.color = '';
    }
  }

  function bind(key) {
    const parts = state.nodes[key];
    parts.input.addEventListener('change', async () => {
      const row = state.rows[key];
      const typed = parts.input.value;
      const parsed = fromInput(typed, row.unit);
      if (parsed.error) {
        parts.input.value = toInput(row.stored, row.unit);
        parts.line.textContent = parsed.error + _range(row);
        parts.line.style.color = 'var(--red)';
        return;
      }
      const asked = parsed.value === null ? '' : formatLimit(parsed.value, row.unit);
      await store(key, parsed.value, asked);
    });
    parts.clear.addEventListener('click', async () => {
      await store(key, null, '');
    });
  }

  await render();
  return { render, state };
}
