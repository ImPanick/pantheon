// SPDX-License-Identifier: AGPL-3.0-or-later
//
// `B2724`. A person's infrastructure as this tab knows it, once: Settings → My
// infrastructure and the Network page are two seats of the same map, and what is
// changed in one is drawn in the other. Every answer from `/api/infrastructure`
// after a change is the whole map, so taking one is replacing this copy.

let _map = { entries: [], suggestions: [], changes: [], plans: [], logins: [], networks: [], learn: true };
const _heard = new Set();

export const current = () => _map;

/** Take the whole map as the server just gave it, and tell every seat but `by`. */
export function take(map, by = null) {
  if (!map || !Array.isArray(map.entries)) return;
  _map = map;
  for (const [who, fn] of _heard) if (who !== by) fn(_map);
}

/** Hear of a change another seat took. Returns what stops it. */
export function listen(who, fn) {
  const row = [who, fn];
  _heard.add(row);
  return () => _heard.delete(row);
}

/** One request. Every path is spelled whole where it is called, so
 *  `check-unreachable.py` sees each route's caller. */
export async function ask(method, path, body) {
  let res;
  try {
    res = await fetch(path, {
      method, credentials: 'same-origin',
      headers: body ? { 'Content-Type': 'application/json' } : {},
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch (_) {
    return { ok: false, sentence: "Pantheon's server did not answer. Nothing was changed." };
  }
  const data = await res.json().catch(() => null);
  if (!res.ok) return { ok: false, data, sentence: (data && typeof data.detail === 'string' && data.detail) || `The server answered ${res.status}.` };
  return { ok: true, data };
}

/** Straight to a file. A configuration holds password hashes, so it is not put on the page. */
export function saveText({ name, text }) {
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([text], { type: 'text/plain' }));
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

export default { current, take, listen, ask };
