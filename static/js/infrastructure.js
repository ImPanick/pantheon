// SPDX-License-Identifier: AGPL-3.0-or-later
//
// `B2721`. Settings → My infrastructure: the map (`infraSurface.js`) in the
// panel's own elements, and the chat card's buttons for a change Apollo made.

import { createSurface } from './infraSurface.js';
import * as Store from './infraStore.js';

let _panel = null;

export async function open() {
  if (!_panel) _panel = createSurface({ part: (name) => document.getElementById(`infra-${name}`) });
  await _panel.open();
}

/** The chat card's Undo, Add it and Dismiss (`agentThread.js`): the sentence
 *  to show in their place. */
export async function answerChange(id, verb) {
  const r = await Store.ask('POST', `/api/infrastructure/changes/${encodeURIComponent(id)}/${verb}`);
  if (r.ok) Store.take(r.data);
  return r.ok ? (r.data.done || 'Done.') : r.sentence;
}
