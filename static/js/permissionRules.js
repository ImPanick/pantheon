// SPDX-License-Identifier: AGPL-3.0-or-later
//
// "Rules you wrote" — `B2328` (`code-ide` plan, P8, permissions parity).
//
// The rules a person writes for themselves, beside the ones an approval card
// offers: never run this, ask me every time before this, and go ahead with
// this. One store (`src/tool_allow_rules.py`), not a second system; this file
// only draws it and writes to it.
//
// Shown on every rung, unlike the allow list in `trustLadder.js`: a "never"
// and an "ask" are obeyed on every rung, in Auto and under the workstation's
// lift, because they only ever make Pantheon more careful. A "yes" written
// here is read on the "Allow listed" rung alone, as every allow rule is, and
// the row says so.
//
// Nothing here is typed into the approval card itself: a person writes a
// rule here, in Settings, on purpose.

const KIND_WORDS = Object.freeze({
  glob: 'Matching a pattern',
  prefix: 'Beginning with',
  exact: 'Exactly',
  any: 'Anything the tool does',
});

const EFFECT_WORDS = Object.freeze({
  deny: 'Never',
  ask: 'Ask me first',
  allow: 'Go ahead',
});

export const PERMISSION_RULES_TITLE = 'Rules you wrote';

export const PERMISSION_RULES_HINT =
  'Write your own rules for what Pantheon may do. “Never” and “Ask me first” '
  + 'hold on every setting above, even Auto. A * in a pattern stands for '
  + 'anything and a ? for one character, so “git push *” stops every push '
  + 'while “git status” still runs. A command joined to another with && or | '
  + 'is checked part by part: one part that is never allowed stops the whole '
  + 'command.';

/** One rule in words, for the list. Pure, so a test can read it. */
export function permissionRuleWords(rule) {
  const r = rule || {};
  const effect = String(r.effect || 'allow').toLowerCase();
  const tool = String(r.tool_name || '').trim() || 'a tool';
  const kind = String(r.match_kind || '').toLowerCase();
  const pattern = String(r.pattern || '').trim();
  let what;
  if (kind === 'any') what = `anything ${tool} does`;
  else if (kind === 'prefix') what = `${tool} with anything beginning “${pattern}”`;
  else if (kind === 'exact') what = `${tool} with exactly “${pattern}”`;
  else what = `${tool} with anything matching “${pattern}”`;
  const where = r.project ? ` in ${r.project}` : '';
  if (effect === 'deny') return `Never: ${what}${where}.`;
  if (effect === 'ask') return `Ask me every time before ${what}${where}.`;
  return `Go ahead without asking: ${what}${where}. Read on the “Allow listed” setting only.`;
}

/** The body the store takes, from the form's values, or an error sentence. */
export function permissionRuleBody(values) {
  const v = values || {};
  const tool = String(v.tool || '').trim();
  const kind = String(v.kind || 'glob').trim().toLowerCase();
  const pattern = String(v.pattern || '').trim();
  const project = String(v.project || '').trim();
  if (!tool) return { error: 'Name the tool the rule is for, such as bash or write_file.' };
  if (kind !== 'any' && !pattern) return { error: 'Write the pattern the rule is about.' };
  if (project && !project.startsWith('/') && !project.startsWith('~')) {
    return { error: 'A project is a folder path, starting with / or ~.' };
  }
  return {
    body: {
      tool_name: tool,
      match_kind: kind,
      pattern: kind === 'any' ? '' : pattern,
      effect: String(v.effect || 'deny').toLowerCase(),
      project,
    },
  };
}

function _el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

function _select(className, words, chosen) {
  const select = document.createElement('select');
  select.className = className;
  Object.entries(words).forEach(([value, label]) => {
    const option = document.createElement('option');
    option.value = value;
    option.textContent = label;
    if (value === chosen) option.selected = true;
    select.appendChild(option);
  });
  return select;
}

async function _read() {
  const res = await fetch('/api/tool-allow-rules', { credentials: 'same-origin' });
  if (!res || !res.ok) return null;
  const data = await res.json();
  return Array.isArray(data && data.rules) ? data.rules.filter(Boolean) : [];
}

/**
 * Draw the editor into `host`, closed. It asks the store nothing until it is
 * opened: `known()` hands it the list the allow-rule probe already read, when
 * there is one, so opening it on the "Allow listed" rung costs no request.
 * `onChange(allRules)` is called with the store's whole list after every
 * change, so the allow list beside it stays true.
 */
export function mountPermissionRules(host, { known, onChange } = {}) {
  if (!host) return null;
  host.textContent = '';
  host.appendChild(_el('div', 'allow-rule-list-title', PERMISSION_RULES_TITLE));
  host.appendChild(_el('p', 'allow-rule-list-hint', PERMISSION_RULES_HINT));
  const open = _el('button', 'allow-rule-revoke permission-rules-open', 'Show and write rules');
  open.type = 'button';
  open.setAttribute('aria-expanded', 'false');
  host.appendChild(open);
  const status = _el('div', 'allow-rule-list-status', '');
  status.setAttribute('role', 'status');
  status.setAttribute('aria-live', 'polite');
  host.appendChild(status);
  const body = _el('div', 'permission-rules-body');
  body.hidden = true;
  host.appendChild(body);

  let rules = [];
  const changed = () => { if (typeof onChange === 'function') onChange(rules.slice()); };

  const form = _el('form', 'permission-rules-form');
  form.noValidate = true;
  const effect = _select('settings-input permission-rules-effect', EFFECT_WORDS, 'deny');
  effect.setAttribute('aria-label', 'What the rule does');
  const tool = _el('input', 'settings-input permission-rules-tool');
  tool.type = 'text';
  tool.value = 'bash';
  tool.setAttribute('aria-label', 'Tool');
  tool.setAttribute('placeholder', 'Tool, such as bash');
  const kind = _select('settings-input permission-rules-kind', KIND_WORDS, 'glob');
  kind.setAttribute('aria-label', 'How the pattern is read');
  const pattern = _el('input', 'settings-input permission-rules-pattern');
  pattern.type = 'text';
  pattern.setAttribute('aria-label', 'Pattern');
  pattern.setAttribute('placeholder', 'git push *');
  const project = _el('input', 'settings-input permission-rules-project');
  project.type = 'text';
  project.setAttribute('aria-label', 'Only in this project (optional)');
  project.setAttribute('placeholder', 'Only in this project folder (optional)');
  const add = _el('button', 'allow-rule-revoke permission-rules-add', 'Add rule');
  add.type = 'submit';
  [effect, tool, kind, pattern, project, add].forEach((node) => form.appendChild(node));
  body.appendChild(form);
  const rows = _el('div', 'allow-rule-list-rows');
  body.appendChild(rows);

  const paint = () => {
    rows.textContent = '';
    // Deny and ask only: a "yes" is listed once, in the allow list above it.
    const written = rules.filter((r) => String(r.effect || 'allow') !== 'allow');
    if (!written.length) {
      rows.appendChild(_el('p', 'allow-rule-list-empty', 'None yet.'));
      return;
    }
    written.forEach((rule) => {
      const row = _el('div', 'allow-rule-row');
      row.dataset.ruleId = String(rule.id || '');
      row.dataset.ruleEffect = String(rule.effect || 'allow');
      const text = _el('span', 'allow-rule-row-text');
      text.appendChild(_el('span', 'allow-rule-row-label', EFFECT_WORDS[rule.effect] || EFFECT_WORDS.allow));
      text.appendChild(_el('span', 'allow-rule-row-sentence', permissionRuleWords(rule)));
      row.appendChild(text);
      const remove = _el('button', 'allow-rule-revoke', 'Remove');
      remove.type = 'button';
      remove.setAttribute('aria-label', `Remove: ${permissionRuleWords(rule)}`);
      remove.addEventListener('click', async () => {
        if (remove.disabled) return;
        remove.disabled = true;
        const key = row.dataset.ruleId;
        let res = null;
        try {
          res = await fetch(`/api/tool-allow-rules/${encodeURIComponent(key)}`, {
            method: 'DELETE',
            credentials: 'same-origin',
          });
        } catch (_) { res = null; }
        if (res && (res.ok || res.status === 404)) {
          rules = rules.filter((r) => String(r.id) !== key);
          status.textContent = 'Removed.';
          paint();
          changed();
        } else {
          remove.disabled = false;
          status.textContent = 'Pantheon could not remove that rule. It still holds.';
        }
      });
      row.appendChild(remove);
      rows.appendChild(row);
    });
  };

  open.addEventListener('click', async () => {
    if (!body.hidden) {
      body.hidden = true;
      open.setAttribute('aria-expanded', 'false');
      open.textContent = 'Show and write rules';
      return;
    }
    let got = typeof known === 'function' ? known() : null;
    if (!Array.isArray(got)) {
      try { got = await _read(); } catch (_) { got = null; }
    }
    if (!Array.isArray(got)) {
      status.textContent = 'Pantheon could not read your rules just now.';
      return;
    }
    rules = got.slice();
    paint();
    body.hidden = false;
    open.setAttribute('aria-expanded', 'true');
    open.textContent = 'Hide';
  });

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const made = permissionRuleBody({
      effect: effect.value, tool: tool.value, kind: kind.value,
      pattern: pattern.value, project: project.value,
    });
    if (made.error) { status.textContent = made.error; return; }
    add.disabled = true;
    let res = null;
    let data = {};
    try {
      res = await fetch('/api/tool-allow-rules', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(made.body),
      });
      data = await res.json();
    } catch (_) { data = {}; }
    add.disabled = false;
    if (res && res.ok && data && data.id) {
      rules = [Object.assign({}, made.body, data)].concat(rules.filter((r) => String(r.id) !== String(data.id)));
      status.textContent = made.body.effect === 'allow'
        ? 'Saved. It is listed under “What Pantheon no longer asks about” and is read on the “Allow listed” setting.'
        : 'Saved. It holds within a few seconds, even in a chat already running.';
      pattern.value = '';
      paint();
      changed();
    } else {
      status.textContent = (data && typeof data.detail === 'string' && data.detail)
        || 'Pantheon could not save that rule.';
    }
  });

  return host;
}

export default { mountPermissionRules, permissionRuleWords, permissionRuleBody };
