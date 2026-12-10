// SPDX-License-Identifier: AGPL-3.0-or-later
// `B2478`. Each compare pane says what an admin set for its model (temperature,
// top-p, context window; `B2476`, `B2477`), in a line under the pane's header.
// Read from the model list the compare view already holds (`/api/models` now
// carries each endpoint's `model_settings`). Nothing in blind mode, where the
// line could tell the models apart.

import state from './state.js';
import { describeModelSettings } from '../modelSettings.js';

/** The admin's settings for the model a pane runs, from the model list. */
export function settingsForPaneModel(selected, models) {
  if (!selected || !Array.isArray(models)) return null;
  const hit = models.find((m) => m && m.id === selected.model
    && (selected.endpointId ? m.endpointId === selected.endpointId : m.url === selected.endpoint));
  return hit && hit.settings ? hit.settings : null;
}

/** The pane's line, or `''`. */
export function paneSettingsLine(selected, models, blind) {
  if (blind) return '';
  const text = describeModelSettings(settingsForPaneModel(selected, models));
  return text ? `Set by an admin: ${text}` : '';
}

/** Draw (or redraw) the line on every pane under `root`. */
export function markPaneSettings(root = document) {
  if (!root || typeof root.querySelectorAll !== 'function') return;
  root.querySelectorAll('.compare-pane').forEach((pane) => {
    const i = Number(pane.dataset.pane);
    const old = pane.querySelector('.pane-model-settings');
    if (old) old.remove();
    const line = paneSettingsLine(state._selectedModels[i], state._fetchModelsCache, state._blindMode);
    if (!line) return;
    const el = document.createElement('div');
    el.className = 'pane-model-settings';
    el.style.cssText = 'font-size:11px;opacity:0.65;padding:2px 10px 4px;';
    el.textContent = line;
    const head = pane.querySelector('.pane-header');
    if (head) head.after(el);
  });
}
