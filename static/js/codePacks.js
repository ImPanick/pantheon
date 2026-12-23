// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * The Languages pane (`code-ide` P34, `B2643`–`B2645`): what the workstation
 * has for each language, part by part (toolchain, language server, debugger,
 * formatter), and one button per pack that installs the rest as the person,
 * with the size shown first and nothing installed without the press. An
 * install's output shows in the pane as it runs. "New project…" makes a
 * project from a language's own generator in `~/projects` and opens it.
 *
 * The server side is `src/code_packs.py`, under `/api/code/packs`.
 */

const POLL_MS = 2000;

/** `code-ide` P34: "About 250 MB to download, 1.1 GB on disk." */
export function sizeLine(pack) {
  const mb = (n) => (n >= 1000 ? `${(n / 1000).toFixed(1).replace(/\.0$/, '')} GB` : `${n} MB`);
  return `About ${mb(pack.download_mb)} to download, ${mb(pack.disk_mb)} on disk.`;
}

/** What the pack's button says, from what the workstation has. */
export function actionFor(pack) {
  if (pack.job && pack.job.running) return null;
  if (pack.ready && pack.installed_by_pantheon) return 'Update';
  if (pack.ready) return null;   // the workstation has every part already
  if (pack.partial || pack.parts.some((p) => p.found)) return 'Install the rest';
  return 'Install';
}

/** One line on how an install ended, or is going. */
export function jobLine(pack) {
  const j = pack.job;
  if (!j) return '';
  const what = j.kind === 'remove' ? 'Removing' : 'Installing';
  if (j.running) return `${what}…`;
  if (j.ok) return j.kind === 'remove' ? 'Removed.' : 'Installed.';
  if (j.exit_code === null || j.exit_code === undefined) return 'Stopped before it finished.';
  if (j.exit_code === 3) return 'Not enough room in your home for this pack.';
  return `${j.kind === 'remove' ? 'Removing' : 'Installing'} stopped with an error (exit ${j.exit_code}). The output is below.`;
}

export function createPacksPane(opts) {
  const { api, btn, status } = opts;
  const node = document.createElement('div');
  node.className = 'cde-packs';
  node.hidden = true;
  node.setAttribute('role', 'tabpanel');
  node.setAttribute('aria-label', 'Languages');
  let data = null;
  let timer = null;
  let loading = null;

  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  };

  async function load() {
    if (loading) return loading;
    loading = (async () => {
      try {
        data = await api('/api/code/packs');
      } catch (e) {
        data = { error: e.message || 'The workstation did not answer.' };
      } finally {
        loading = null;
      }
      paint();
      schedule();
    })();
    return loading;
  }

  function schedule() {
    clearTimeout(timer);
    timer = null;
    const busy = data && (data.packs || []).some((p) => p.job && p.job.running);
    if (busy && !node.hidden) timer = setTimeout(load, POLL_MS);
  }

  function paint() {
    node.textContent = '';
    const head = el('div', 'cde-packs-head');
    head.appendChild(el('span', '', 'Languages'));
    if (data && typeof data.free_mb === 'number') {
      head.appendChild(el('span', 'cde-packs-free', `${(data.free_mb / 1000).toFixed(1)} GB free`));
    }
    node.appendChild(head);
    const top = el('div', 'cde-packs-top');
    top.appendChild(btn('New project…', () => newProject(), 'cde-btn-primary'));
    top.appendChild(btn('Check again', () => load()));
    node.appendChild(top);
    if (!data) { node.appendChild(el('p', 'cde-packs-empty', 'Looking at your workstation…')); return; }
    if (data.error) { node.appendChild(el('p', 'cde-packs-empty', data.error)); return; }
    node.appendChild(el('p', 'cde-packs-empty', 'Each pack installs as you, under ~/.local/share/pantheon/packs, from the language’s own publisher. Nothing runs until you press Install.'));
    const list = el('ul', 'cde-packs-list');
    for (const p of data.packs || []) list.appendChild(card(p));
    node.appendChild(list);
  }

  function card(p) {
    const li = el('li', `cde-pack${p.ready ? ' is-ready' : ''}`);
    li.dataset.pack = p.id;
    const title = el('div', 'cde-pack-title');
    title.appendChild(el('span', 'cde-pack-name', p.name));
    title.appendChild(el('span', 'cde-pack-state', p.ready ? 'Ready' : 'Not complete'));
    li.appendChild(title);
    li.appendChild(el('p', 'cde-pack-langs', p.languages.join(', ')));
    const parts = el('ul', 'cde-pack-parts');
    for (const part of p.parts) {
      const row = el('li', `cde-pack-part${part.found ? ' is-found' : ''}`);
      row.appendChild(el('span', 'cde-pack-dot'));
      row.appendChild(el('span', 'cde-pack-role', part.role));
      const n = el('span', 'cde-pack-pname', part.name);
      n.title = part.found ? `Found at ${part.found}` : `${part.command} is not on your PATH`;
      row.appendChild(n);
      parts.appendChild(row);
    }
    li.appendChild(parts);
    li.appendChild(el('p', 'cde-pack-size', sizeLine(p)));
    if (p.note) li.appendChild(el('p', 'cde-pack-note', p.note));
    const acts = el('div', 'cde-pack-acts');
    const what = actionFor(p);
    if (what) {
      const b = btn(what, () => install(p), what === 'Update' ? '' : 'cde-btn-primary');
      if (!p.fits) b.title = 'There is not enough room free in your home for this pack.';
      acts.appendChild(b);
    }
    if (p.job && p.job.running) acts.appendChild(btn('Stop', () => stop(p)));
    if ((p.installed_by_pantheon || p.partial) && !(p.job && p.job.running)) {
      acts.appendChild(btn('Remove', () => remove(p), 'cde-btn-danger'));
    }
    if (acts.childNodes.length) li.appendChild(acts);
    const line = jobLine(p);
    if (line) {
      const say = el('p', `cde-pack-job${p.job.running ? '' : p.job.ok ? ' is-ok' : ' is-bad'}`, line);
      say.setAttribute('aria-live', 'polite');
      li.appendChild(say);
      if (p.job.tail) {
        const log = el('pre', 'cde-pack-log', p.job.tail.split('\n').slice(-14).join('\n'));
        li.appendChild(log);
      }
    }
    return li;
  }

  async function install(p) {
    const ok = await opts.confirm({
      title: `Install the ${p.name} pack?`,
      text: `${sizeLine(p)} It installs as you, needs no admin, and puts its tools on your PATH: ${p.parts.map((x) => x.name).join(', ')}.${p.fits ? '' : ' Your home may not have room for it.'}`,
      yes: 'Install',
    });
    if (!ok) return;
    await start(p, false);
  }

  async function remove(p) {
    const ok = await opts.confirm({
      title: `Remove the ${p.name} pack?`,
      text: 'Only what the pack installed goes. Your projects and anything you installed yourself stay.',
      yes: 'Remove',
      danger: true,
    });
    if (!ok) return;
    await start(p, true);
  }

  async function start(p, removing) {
    try {
      await api('/api/code/packs/install', { method: 'POST', body: { pack: p.id, remove: removing } });
    } catch (e) {
      status(e.message, 'error');
      return;
    }
    status(removing ? `Removing the ${p.name} pack…` : `Installing the ${p.name} pack…`);
    await load();
  }

  async function stop(p) {
    try { await api('/api/code/packs/stop', { method: 'POST', body: { pack: p.id } }); } catch (e) { status(e.message, 'error'); }
    await load();
  }

  /** "New project…": a template and a name; the project opens once made. */
  async function newProject() {
    if (!data || !data.templates) await load();
    const templates = (data && data.templates) || [];
    if (!templates.length) { status('The workstation did not answer; try again.', 'error'); return; }
    const pick = el('label', 'cde-field');
    pick.appendChild(el('span', 'cde-field-l', 'Kind of project'));
    const sel = el('select', 'cde-input');
    for (const t of templates) {
      const o = el('option', '', t.ready ? t.name : `${t.name} (needs the ${t.pack_name} pack)`);
      o.value = t.id;
      sel.appendChild(o);
    }
    const first = templates.find((t) => t.ready);
    if (first) sel.value = first.id;
    pick.appendChild(sel);
    const got = await opts.dialog({
      title: 'New project',
      text: 'Made in your projects folder with the language’s own generator, then opened.',
      fields: [{ name: 'name', label: 'Name', value: '', placeholder: 'my-app' }],
      node: pick,
      buttons: [{ id: 'make', label: 'Make it', primary: true }, { id: 'cancel', label: 'Cancel' }],
    });
    if (!got || got.button !== 'make') return;
    const t = templates.find((x) => x.id === sel.value);
    if (t && !t.ready) { status(`${t.name} needs the ${t.pack_name} pack. Install it in Languages first.`, 'error'); opts.show && opts.show(); return; }
    status(`Making ${got.values.name}…`);
    try {
      const made = await api('/api/code/packs/new', { method: 'POST', body: { template: sel.value, name: got.values.name } });
      status(`Made ${got.values.name}.`);
      opts.openProject(made.path);
    } catch (e) {
      status(e.message, 'error');
    }
  }

  return {
    node,
    newProject,
    load,
    show() { node.hidden = false; load(); },
    hide() { node.hidden = true; clearTimeout(timer); timer = null; },
  };
}
