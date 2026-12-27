// SPDX-License-Identifier: AGPL-3.0-or-later
// The live file is the unit of discussion and review. Roster data for the
// project is deliberately separate from carets in this particular document.
const rev = n => Number.isInteger(n) ? 'r' + n : 'disk copy';
const clip = (s, n = 80) => String(s || '').slice(0, n);
const hue = n => 'cde-peer-c' + Math.max(0, Math.min(7, Number(n) || 0));
const initials = name => String(name || '?').trim().split(/\s+/).slice(0, 2).map(s => Array.from(s)[0]).join('').toUpperCase();
const set = (node, text) => { if (node.textContent !== text) node.textContent = text; };

export function createTogether({ el: makeElement, btn, ibtn, svg, win, cm, active, viewer, role, split, two, dialog,
                                 status, save, share, base, project, openTeam, open }) {
  let frame = 0, gone = false, checkReview, roster = {}, peopleKey, teamKey, chatKey, noticeKey;
  let showing = null, sending = false;
  const drafts = new WeakMap();
  const make = (icon, name, fn, cls = '') => {
    const b = btn('', fn, 'cde-together-btn ' + cls);
    b.append(svg(icon, 14), makeElement('span', '', name));
    return b;
  };
  const group = (cls, label) => {
    const row = makeElement('div', cls);
    row.setAttribute('role', 'group');
    row.setAttribute('aria-label', label);
    return row;
  };
  const card = makeElement('div', 'cde-team-panel');
  const head = makeElement('div', 'cde-team-title');
  const where = makeElement('strong');
  const invite = make('plus', 'Share', share);
  invite.title = 'Share this project or manage access';
  head.append(where, invite);
  const members = makeElement('div', 'cde-team-members');
  const log = makeElement('div', 'cde-team-log');
  log.setAttribute('role', 'log');
  log.setAttribute('aria-label', 'Temporary file discussion');
  const messageBox = makeElement('div', 'cde-team-write');
  const input = makeElement('textarea');
  input.rows = 2;
  input.placeholder = 'Message people in this file…';
  input.maxLength = 1000;
  input.setAttribute('aria-label', 'Message people in this file');
  const send = btn('Send', post, 'cde-btn-primary');
  const hint = makeElement('small');
  const error = makeElement('small', 'cde-team-error');
  error.setAttribute('role', 'alert');
  messageBox.append(input, send, hint, error);
  card.append(head, members, log, messageBox);
  const people = btn('', openTeam, 'cde-team-open');
  people.title = 'People in this project and file discussion';
  const liveBar = group('cde-live-strip', 'Live collaboration');
  const summary = btn('', openTeam, 'cde-live-members');
  const dot = makeElement('i');
  const health = makeElement('strong');
  const detail = makeElement('span');
  summary.append(dot, health, detail);
  const panes = make('split', 'Two views', split);
  panes.title = 'Toggle a second editor group';
  liveBar.append(summary, panes);
  const footer = group('cde-live-foot', 'Shared file revisions');
  const snapshot = make('branch', '', () => inspect(), 'cde-snapshot');
  snapshot.title = 'Compare the last save with the shared file';
  const undo = make('undo', 'Undo mine', () => {
    const view = active()?.view;
    if (view && !viewer()) { cm.commands.undo(view); view.focus(); }
  }, 'cde-undo-mine');
  undo.title = 'Undo my last edit in this view (Ctrl+Z)';
  const write = make('save', 'Save', () => { if (active() && !viewer()) save(active().doc); }, 'cde-live-save');
  write.title = 'Save the shared file (Ctrl+S)';
  footer.append(snapshot, undo, write);
  const notice = makeElement('div', 'cde-review-notice');
  const echo = makeElement('div', 'cde-review-notice cde-review-echo');
  notice.setAttribute('role', 'status');
  liveBar.hidden = footer.hidden = notice.hidden = echo.hidden = true;
  win.center.insertBefore(liveBar, win.groups);
  win.center.append(footer, notice);

  function err(e) { return e?.message || 'Could not reach the shared file. Try again.'; }

  async function post() {
    const doc = active()?.doc;
    const text = input.value;
    if (sending || !text.trim() || !doc?.live || viewer()) return;
    sending = true;
    send.disabled = true;
    error.textContent = '';
    try {
      await doc.live.review('message', { message: text });
      if (drafts.get(doc) === text) {
        drafts.delete(doc);
        if (doc === showing) input.value = '';
      }
      if (doc === showing) input.focus();
    } catch (e) {
      if (doc === showing) error.textContent = err(e);
    } finally { sending = false; schedule(); }
  }
  input.addEventListener('input', () => {
    if (showing) drafts.set(showing, input.value);
    send.disabled = sending || !input.value.trim();
  });
  input.addEventListener('keydown', e => {
    if (e.key !== 'Enter' || e.shiftKey || e.isComposing) return;
    e.preventDefault();
    e.stopPropagation();
    post();
  });

  function jump(offset) {
    const view = active()?.view;
    if (!view) return;
    const at = Math.min(Math.max(0, offset), view.state.doc.length);
    view.dispatch({ effects: cm.view.EditorView.scrollIntoView(at, { y: 'center' }) });
    view.focus();
  }
  function member(p, text, onClick) {
    const row = onClick ? btn('', onClick, 'cde-team-person') : makeElement('div', 'cde-team-person');
    row.append(makeElement('span', 'cde-face ' + hue(p.color), initials(p.name)),
      makeElement('b', '', p.name), makeElement('span', '', text));
    return row;
  }

  function paintTeam(doc, view, live, peers, other, activity) {
    if (showing !== doc) {
      showing = doc;
      input.value = drafts.get(doc) || '';
      error.textContent = '';
      chatKey = teamKey = null;
    }
    const known = !!live && !!activity;
    const me = { name: 'You', color: live?.color() };
    const access = role();
    const rows = [member(me, access ? access[0].toUpperCase() + access.slice(1) : 'Private project')];
    const lines = peers.map(p => {
      const at = p.sel?.head;
      return Number.isInteger(at) && view ? view.state.doc.lineAt(Math.min(view.state.doc.length, Math.max(0, at))).number : 0;
    });
    const key = JSON.stringify([project(), doc?.path, me, role(), peers.map(({ id, name, color, viewer }) => [id, name, color, viewer]), lines, other]);
    if (teamKey !== key) {
      teamKey = key;
      where.textContent = doc ? base(doc.path) : base(project()) || 'Team';
      invite.hidden = !!role() && role() !== 'owner';
      for (const [i, p] of peers.entries()) {
        const label = p.same_user ? 'Your other view' : p.viewer ? 'Viewer' : p.kind === 'agent' ? 'Agent' : 'Editor';
        rows.push(member(p, label + (lines[i] ? ' · L' + lines[i] : ''), lines[i] ? () => {
          const latest = doc.peers.find(x => x.id === p.id);
          if (latest?.sel) jump(latest.sel.head);
        } : null));
      }
      if (other.length) rows.push(makeElement('small', '', 'Elsewhere in this project'));
      for (const p of other) {
        const path = p.files?.[0];
        rows.push(member(p, path ? base(path) : 'In project', path ? () => open(path) : null));
      }
      members.replaceChildren(...rows);
    }
    const messages = activity?.messages || [];
    const key2 = [known, messages.at(-1)?.id, viewer(), !!doc, !!role()].join('/');
    if (key2 !== chatKey) {
      chatKey = key2;
      const atEnd = !log.children.length || log.scrollHeight - log.scrollTop - log.clientHeight < 36;
      const rows = messages.map(m => {
        const row = makeElement('div', 'cde-team-message');
        row.append(makeElement('b', '', m.author), makeElement('small', '', rev(m.version)), makeElement('p', '', m.text));
        return row;
      });
      if (!rows.length) rows.push(makeElement('p', 'cde-team-empty', !doc ? 'Open a text file to see who is editing it.'
        : !known ? 'File discussion needs a live connection.'
        : role() ? 'Talk about this file with the people editing it.' : 'Share the project to work here together.'));
      log.replaceChildren(...rows);
      if (atEnd) log.scrollTop = log.scrollHeight;
    }
    input.disabled = !known || !live.connected() || viewer();
    send.disabled = input.disabled || sending || !input.value.trim();
    hint.textContent = viewer() ? 'View only' : 'Temporary · last 50 messages in this live file';
  }

  function paintNotice(doc, activity) {
    const item = activity?.proposals?.[0] || activity?.drafts?.[0];
    const key = JSON.stringify([doc?.path, item, activity?.proposals?.length, viewer()]);
    if (key === noticeKey) return;
    noticeKey = key;
    for (const n of [notice, echo]) {
      n.hidden = !item;
      n.replaceChildren();
      if (!item) continue;
      const title = !item.id ? 'Drafting a change' : item.ready ? 'Updated proposal' : 'Overlapping edit';
      const count = activity.proposals.length;
      const who = clip(item.name);
      const line = 'line ' + item.line;
      const what = item.ready ? who + ' · review the combined change on ' + line + '.'
        : item.id ? (item.editor || 'Someone') + ' changed ' + line + ' after ' + who + ' started.'
        : who + ' · ' + line + ' · not yet applied';
      const copy = makeElement('div');
      copy.append(makeElement('strong', '', title + (count > 1 ? ' · 1 of ' + count : '')), makeElement('span', '', what));
      n.append(svg(item.id ? 'branch' : 'agent'), copy);
      if (item.id) n.append(btn(viewer() || item.ready ? 'Review' : 'Resolve', () => inspect(item.id), 'cde-btn-primary'));
    }
  }

  // Text only. This is the exact source corresponding to the labelled
  // revision. Running the application or an HTML preview is a separate action.
  function source(label, text, line, cls) {
    const section = makeElement('section', 'cde-review-source ' + cls);
    section.append(makeElement('strong', '', label + (line ? ' · L' + line : '')));
    const lines = text.split('\n');
    if (line) {
      const n = Math.min(lines.length, Math.max(1, line));
      section.append(makeElement('pre', '', lines[n - 1] || '⟨empty line⟩'));
      const full = makeElement('details');
      full.append(makeElement('summary', '', 'Full source · ' + lines.length + ' lines'), makeElement('pre', '', text));
      section.append(full);
    } else section.append(makeElement('pre', '', text || '⟨empty file⟩'));
    return section;
  }

  let request = 0;
  async function inspect(id) {
    const doc = active()?.doc;
    const live = doc?.live;
    if (!live || !live.connected()) return;
    const serial = ++request;
    const current = () => !gone && serial === request && doc === active()?.doc && live === doc.live;
    const back = document.activeElement;
    let action = 'inspect', version;
    try {
      while (current()) {
        const result = await live.review(action, { proposal: id, version });
        if (!current()) return;
        if (action === 'apply' || action === 'keep') {
          status(action === 'apply' ? 'Applied to the shared file.' : 'Kept the shared edit.');
          return;
        }
        const p = result.proposal;
        version = result.version;
        const node = makeElement('div', 'cde-review-sources');
        const alert = makeElement('p', 'cde-review-alert');
        alert.setAttribute('role', 'alert');
        node.append(alert);
        if (p) node.append(source(p.name + ' started from ' + (p.base == null ? 'an earlier read' : rev(p.base)),
          result.base, result.base_line ?? p.line, 'is-base'));
        node.append(source('Saved · ' + rev(result.saved_version), result.saved, result.saved_line ?? p?.line, 'is-saved'),
          source('Shared · ' + rev(version), result.shared, p?.line, 'is-shared'));
        const buttons = [{ id: 'close', label: 'Close' }];
        if (p) {
          node.append(source(p.name + (p.ready ? ' · combined with ' + rev(version) : ' · original proposal'),
            result.proposed, result.proposed_line ?? p.line, 'is-proposed'));
          if (!viewer()) {
            buttons.push({ id: 'keep', label: 'Keep shared' });
            buttons.push(p.ready ? { id: 'apply', label: 'Apply to shared', primary: true }
              : { id: 'refresh', label: 'Update proposal', primary: true });
          }
        }
        const resultDialog = dialog({
          title: base(doc.path) + (p ? ' · line ' + p.line : ' · source preview'),
          text: p ? p.ready ? 'Review the combined source before applying. Saving is separate.'
            : 'The shared edit is intact. Updating the proposal only prepares a comparison.'
            : 'The workstation reads the saved file. Edits still syncing are excluded from this snapshot.',
          node, buttons, wide: true,
        });
        const stale = () => !current() || live.pending() || !live.connected() || live.version() !== version
          || (p && !doc.activity?.proposals?.some(x => x.id === id));
        const check = () => {
          const changed = stale();
          set(alert, changed ? 'The file changed or is still syncing. Close and reopen for a fresh comparison.' : '');
          for (const b of win.layer.querySelectorAll('.cde-dialog-acts button:not([data-id="close"])')) b.disabled = !!changed;
        };
        checkReview = check;
        check();
        const next = await resultDialog;
        if (checkReview === check) checkReview = null;
        if (!next || stale() || next.button === 'close') return;
        action = next.button;
      }
    } catch (e) {
      if (current()) {
        await dialog({ title: 'Review paused', text: err(e), buttons: [{ id: 'close', label: 'Close' }] });
      }
    } finally {
      if (current() && back?.isConnected && win.layer.hidden) back.focus();
    }
  }

  function paint() {
    frame = 0;
    if (gone) return;
    const { doc, view } = active() || {};
    const live = doc?.live?.isLive() ? doc.live : null;
    const activity = doc?.activity;
    const peers = doc?.peers || [];
    // Keep the individual cursors, but count each teammate only once.
    const views = peers.filter(p => p.kind === 'person' || !p.kind);
    const humans = [...new Map(views.filter(p => !p.same_user).map(p => [p.name, p])).values()];
    const here = new Set(views.map(p => p.name));
    const other = (roster.people || []).filter(p => !p.you && !here.has(p.name));
    const all = [{ name: 'You', color: live?.color() }, ...humans, ...other];
    const pKey = JSON.stringify(all.map(p => [p.name, p.color]));
    if (pKey !== peopleKey) {
      peopleKey = pKey;
      people.replaceChildren(...all.slice(0, 4).map(p => {
        const f = makeElement('span', 'cde-face ' + hue(p.color), initials(p.name));
        f.title = p.name;
        return f;
      }));
      if (all.length > 4) people.append(makeElement('span', '', '+' + (all.length - 4)));
      people.append(svg('team', 16));
      people.setAttribute('aria-label', 'Team · ' + all.map(p => p.name).join(', '));
    }
    if (card.isConnected && !card.hidden && !card.closest('[hidden]')) paintTeam(doc, view, live, peers, other, activity);
    paintNotice(doc, activity);
    checkReview?.();
    liveBar.hidden = footer.hidden = !live;
    if (!live) return;
    const agents = new Set(peers.filter(p => p.kind === 'agent').map(p => p.name));
    for (const a of [...(activity?.drafts || []), ...(activity?.proposals || [])]) agents.add(a.name);
    const count = humans.length + 1;
    const hereNow = count > 1 ? count + ' people' : views.length ? 'You · ' + (views.length + 1) + ' views' : 'Only you';
    set(health, live.connected() ? 'Live' : 'Reconnecting');
    set(detail, [agents.size && count === 1 ? 'You' : hereNow, ...agents].join(' + ') + (viewer() ? ' · View only' : ''));
    summary.classList.toggle('is-offline', !live.connected());
    panes.setAttribute('aria-pressed', String(two()));
    set(panes.lastChild, two() ? 'One view' : 'Two views');
    const label = live.pending() ? 'Syncing…' : 'Shared ' + rev(live.version());
    const disk = activity ? (activity.saved == null ? 'Saved on disk' : 'Saved ' + rev(activity.saved))
      : live.unsaved() ? 'Unsaved' : 'Saved';
    set(snapshot.lastChild, label + ' · ' + disk);
    snapshot.disabled = !activity || !live.connected();
    undo.disabled = viewer() || !view || !cm.commands.undoDepth(view.state);
    write.disabled = viewer() || !live.unsaved() || !live.connected();
  }

  function schedule() {
    if (!frame && !gone) frame = requestAnimationFrame(paint);
  }
  schedule();
  return {
    people, card, echo, schedule,
    presence(data) { roster = data || {}; schedule(); },
    destroy() { gone = true; cancelAnimationFrame(frame); card.remove(); echo.remove(); },
  };
}
