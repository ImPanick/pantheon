// SPDX-License-Identifier: AGPL-3.0-or-later
import {
  getSettingsPanel,
  harvestSettingsControlText,
  searchSettingsPanels,
  settingsGroupHeading,
} from './registry.js';

const _boundModals = new WeakSet();

// `H15`. The control index, harvested from the markup the first time somebody
// searches and re-harvested when the modal's contents change.
//
// Lazy rather than at load: panels are populated as they are opened, so
// building this at startup would index whatever happened to exist then and
// quietly miss the rest — which is a subtler version of the bug being fixed.
const _controlText = new WeakMap();

// Exported for `P9-01`: the command palette searches the same panels with the
// same harvested words, and shares this cache rather than walking the modal a
// second way.
//
// `B1570`: per viewer. The harvest keeps only the words of the cards `viewer`
// is shown, so one modal holds one cache per audience — a status that arrives
// after the first search (an operator first read as nobody) is a new key, not
// an operator searching a guest's words or a guest an admin's.
export function controlTextFor(modalEl, viewer = {}) {
  if (!modalEl) return {};
  const key = `${viewer.isAdmin === true ? 'a' : ''}${viewer.runsInstance === true ? 'o' : ''}`;
  let byViewer = _controlText.get(modalEl);
  if (!byViewer) { byViewer = new Map(); _controlText.set(modalEl, byViewer); }
  const cached = byViewer.get(key);
  // Re-harvest when a panel that had no text now has some: panel bodies are
  // filled in on first open, and a cache taken before that is a cache of
  // nothing.
  const fresh = harvestSettingsControlText(modalEl, viewer);
  const gained = !cached || Object.keys(fresh).some(
    id => (fresh[id] || '').length > (cached[id] || '').length);
  if (gained) {
    byViewer.set(key, fresh);
    return fresh;
  }
  return cached;
}

/** `SET-U-13` (P23-03). A non-admin's result said "Workstation ·
 *  Administration" — a group whose heading their nav hides. The group is named
 *  only to someone who can see it. `B1206`: and by the heading the nav draws
 *  (*Admin*), never by a label it does not. */
function groupLabelFor(panel, isAdmin = true, runsInstance = false) {
  return settingsGroupHeading(panel, { isAdmin, runsInstance });
}

function clearResults(resultsEl) {
  if (!resultsEl) return;
  resultsEl.replaceChildren();
  resultsEl.classList.add('hidden');
}

function getResultButtons(resultsEl) {
  if (!resultsEl) return [];
  return Array.from(resultsEl.querySelectorAll('[data-settings-search-result]'));
}

function setActiveResult(resultsEl, index) {
  const buttons = getResultButtons(resultsEl);
  if (!buttons.length) return -1;

  let next = index;
  if (next < 0) next = buttons.length - 1;
  if (next >= buttons.length) next = 0;

  buttons.forEach((button, buttonIndex) => {
    const active = buttonIndex === next;
    button.classList.toggle('active', active);
    button.setAttribute('aria-selected', active ? 'true' : 'false');
  });

  if (typeof buttons[next].scrollIntoView === 'function') {
    buttons[next].scrollIntoView({ block: 'nearest' });
  }

  return next;
}

export function bindSettingsSearch(modalEl, options = {}) {
  if (!modalEl || _boundModals.has(modalEl)) return;

  const input = modalEl.querySelector('#settings-nav-search');
  const resultsEl = modalEl.querySelector('#settings-nav-search-results');

  if (!input || !resultsEl) return;
  _boundModals.add(modalEl);

  const isAdmin = typeof options.isAdmin === 'function'
    ? options.isAdmin
    : () => false;
  // `B1563`. An operator finds the panels the nav shows them.
  const runsInstance = typeof options.runsInstance === 'function'
    ? options.runsInstance
    : () => false;

  const openPanel = typeof options.openPanel === 'function'
    ? options.openPanel
    : () => {};

  const toggle = modalEl.querySelector('#settings-find-toggle');
  const status = modalEl.querySelector('#settings-find-status');
  let activeIndex = -1;
  let dismiss = null;

  function hideResults() {
    activeIndex = -1;
    clearResults(resultsEl);
    input.setAttribute('aria-expanded', 'false');
    input.removeAttribute?.('aria-activedescendant');
    if (status) status.textContent = '';
  }

  function reset() {
    input.value = '';
    hideResults();
  }

  // Narrow Settings uses the same field, role-aware registry and navigation
  // as the desktop. The existing menu stack owns Back, Escape and click-away.
  function setCompact(open) {
    toggle.setAttribute('aria-expanded', String(open));
    toggle.setAttribute('aria-label', open ? 'Close settings search' : 'Find settings');
    toggle.textContent = open ? 'Close' : 'Find';
  }
  toggle?.addEventListener('click', () => {
    if (dismiss) { dismiss(); return; }
    setCompact(true);
    input.focus();
    dismiss = options.bindMenuDismiss(input.parentElement, () => {
      const restore = document.activeElement === input;
      dismiss = null;
      reset();
      setCompact(false);
      if (restore) toggle.focus({ preventScroll: true });
    }, ev => !input.parentElement.contains(ev.target) && !toggle.contains(ev.target));
  });

  function activateResult(button) {
    const panelId = button?.dataset?.settingsSearchResult;
    if (!panelId || !getSettingsPanel(panelId)) return;

    if (dismiss) dismiss(); else reset();
    openPanel(panelId);
    // Integrations opens its own Workbench room. Only focus an actual
    // Settings selection, never a navigation link through to another tool.
    const current = modalEl.querySelector('[data-settings-tab].active');
    if (current?.dataset.settingsTab === panelId) current.focus?.({ preventScroll: true });
  }

  function render() {
    const query = input.value.trim();
    hideResults();
    if (!query) return;

    const viewer = { isAdmin: isAdmin(), runsInstance: runsInstance() };
    const matches = searchSettingsPanels(query, {
      ...viewer,
      controlText: controlTextFor(modalEl, viewer),   // `B1570`: this viewer's cards' words
    });

    input.setAttribute('aria-expanded', 'true');
    if (status) status.textContent = matches.length
      ? matches.length + (matches.length === 1 ? ' result' : ' results') : 'No settings found';
    if (!matches.length) {
      const empty = document.createElement('div');
      empty.className = 'settings-search-empty';
      empty.textContent = 'No settings found';
      resultsEl.appendChild(empty);
      resultsEl.classList.remove('hidden');
      return;
    }

    for (const panel of matches) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'settings-search-result';
      button.setAttribute('data-settings-search-result', panel.id);
      button.setAttribute('role', 'option');
      button.setAttribute('tabindex', '-1');
      button.id = 'settings-match-' + panel.id;
      button.setAttribute('aria-selected', 'false');

      const label = document.createElement('span');
      label.className = 'settings-search-result-label';
      label.textContent = panel.label;

      const group = document.createElement('span');
      group.className = 'settings-search-result-group';
      group.textContent = groupLabelFor(panel, isAdmin(), runsInstance());

      button.append(label, group);
      button.addEventListener('mousedown', event => event.preventDefault());
      button.addEventListener('click', () => activateResult(button));
      resultsEl.appendChild(button);
    }

    resultsEl.classList.remove('hidden');
  }

  input.addEventListener('input', render);

  input.addEventListener('focus', () => {
    if (input.value.trim()) render();
  });

  input.addEventListener('keydown', event => {
    if (event.isComposing) return;
    const buttons = getResultButtons(resultsEl);
    if (event.key === 'Tab') {
      if (dismiss) dismiss(); else hideResults();
      return;
    }
    if (event.key === 'Escape') {
      if (!input.value && resultsEl.classList.contains('hidden')) return;
      event.preventDefault();
      event.stopPropagation();
      reset();
      return;
    }

    if (!buttons.length) return;

    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      activeIndex = setActiveResult(resultsEl, activeIndex + (event.key === 'ArrowDown' ? 1 : -1));
      input.setAttribute('aria-activedescendant', buttons[activeIndex].id);
      return;
    }

    if (event.key === 'Enter') {
      const target = buttons[activeIndex >= 0 ? activeIndex : 0];
      if (!target) return;
      event.preventDefault();
      activateResult(target);
    }
  });

  modalEl.addEventListener('mousedown', event => {
    if (event.target === input || resultsEl.contains(event.target)) return;
    if (!dismiss) hideResults();
  });

  return { reset, render };
}
