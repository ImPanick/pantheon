// SPDX-License-Identifier: AGPL-3.0-or-later
// Code is one Workstation surface. Keep one copy of the live Code window,
// the site's Chat/Apollo session, the project lanes, and the navigation rail.
import { createTogether } from './codeTogether.js';
import { registerMenuDismiss } from './escMenuStack.js';

const byId = id => document.getElementById(id);
const RAIL = {
  'rail-chats': 'Chats', 'rail-documents': 'Documents', 'rail-boards': 'Boards',
  'rail-agents': 'Agents', 'rail-tasks': 'Tasks', 'rail-code': 'Workstation',
  'rail-research': 'Research', 'rail-email': 'Mail', 'rail-calendar': 'Calendar',
};

export function createCodeWorkspace(deps) {
  const { win, chat, el: makeElement, btn, ibtn, svg, page, quick, keys, dialog, status } = deps;
  const root = document.documentElement;
  const host = byId('chat-container');
  const ws = byId('ck-workspace');
  const rail = byId('icon-rail');
  const more = makeElement('button', 'icon-rail-btn cde-rail-more');
  more.type = 'button';
  more.setAttribute('aria-expanded', 'false');
  more.setAttribute('aria-label', 'More navigation tiles');
  const dots = makeElement('span', '', '•••');
  dots.setAttribute('aria-hidden', 'true');
  const moreText = makeElement('span', 'cde-tile-label', 'More');
  more.append(dots, moreText);
  more.addEventListener('click', () => {
    const expanded = rail.toggleAttribute('data-code-extras');
    more.setAttribute('aria-expanded', String(expanded));
    moreText.textContent = expanded ? 'Less' : 'More';
  });
  const ac = new AbortController();
  const on = (node, event, fn, capture = false) => node?.addEventListener(event, fn, { signal: ac.signal, capture });
  let layout = '', mode = 'native', focus = false, frame = 0, closed = false;
  let narrow = false, autoHidden = false, unregisterFiles, unregisterChat;
  const compact = () => layout === 'compact';
  const team = createTogether({ ...deps, openTeam });
  const discussion = makeElement('section', 'cde-discussion');
  discussion.setAttribute('aria-label', 'Workstation chats');
  const title = makeElement('div', 'cde-discussion-title');
  title.append(makeElement('span', 'cde-wordmark', 'Pantheon'),
    ibtn('search', 'Search chats and commands', () => byId('rail-search-btn')?.click()),
    ibtn('plus', 'New chat', () => { choose('chat'); byId('sidebar-new-chat-btn')?.click(); }),
    ibtn('menu', 'Show or hide navigation', toggleDrawer));
  const back = ibtn('x', 'Back to Code', () => closeDiscussion(true), 'cde-discussion-back');
  title.append(back);
  const tabs = makeElement('div', 'cde-conversations');
  tabs.setAttribute('role', 'group');
  tabs.setAttribute('aria-label', 'Conversation');
  const agent = makeElement('div', 'cde-project-agent');
  on(agent, 'keydown', keys, true);
  const controls = new Map();
  for (const [id, name, icon] of [['chat', 'Chat', 'chat'], ['apollo', 'Apollo', 'gear'],
    ['agent', 'Code agent', 'agent'], ['team', 'Team', 'team']]) {
    const b = btn('', () => choose(id), 'cde-conversation-mode');
    b.dataset.conversation = id;
    b.append(svg(icon, 14), makeElement('span', '', name));
    b.title = id === 'agent' ? 'Project agent chats' : name;
    controls.set(id, b);
    tabs.append(b);
  }
  discussion.append(title, tabs, team.echo, agent, team.card);

  const presence = win.content.querySelector('.cde-presence');
  const goal = presence?.querySelector('.cde-presence-goal');
  const head = makeElement('div', 'cde-station-head');
  const brand = makeElement('strong');
  brand.append(svg('monitor', 17), makeElement('span', '', 'Workstation'));
  const surfaces = makeElement('div', 'cde-station-tabs');
  surfaces.setAttribute('role', 'group');
  surfaces.setAttribute('aria-label', 'Workstation surfaces');
  for (const [key, label, icon] of [['code', 'Code', 'code'], ['vm', 'Desktop', 'monitor'],
    ['browser', 'Browser', 'globe'], ['phone', 'Mobile', 'mobile']]) {
    const b = btn('', () => surface(key), 'cde-station-tab');
    b.append(svg(icon, 15), makeElement('span', '', label));
    b.dataset.station = key;
    b.title = label;
    b.setAttribute('aria-label', label);
    b.setAttribute('aria-pressed', String(key === 'code'));
    surfaces.append(b);
  }
  const focusBtn = ibtn('maximize', 'Focus the editor', () => { focus = !focus; placed(); }, 'cde-station-focus');
  head.append(brand, surfaces, focusBtn);
  // Chat, the drawer and the project lanes share the editor's region cycle.
  on(host, 'keydown', e => {
    if (layout && e.key === 'F6' && !agent.contains(e.target)) keys(e);
  }, true);
  win.content.insertBefore(head, win.header);
  const find = btn('', quick, 'cde-station-find');
  find.append(svg('search', 14), makeElement('span', '', 'Find files or run a command'), makeElement('kbd', '', 'Ctrl P'));
  find.title = 'Find files or run a command (Ctrl+P)';
  win.projectBtn.after(find, team.people);
  head.hidden = true;
  const mobileTeam = ibtn('team', 'Team and file discussion', openTeam, 'cde-team-compact');
  const conversation = ibtn('chat', 'Chat, Apollo and team', () => choose('native'), 'cde-open-conversation');
  win.projectBtn.after(conversation);
  // Only one copy of the conversation is ever mounted. On a narrow screen
  // it is a sheet over the editor and dismisses before the Code window.
  function closeDiscussion(restore = false) {
    unregisterChat?.();
    unregisterChat = null;
    delete root.dataset.codeConversation;
    win.content.inert = false;
    if (restore) conversation.focus();
  }
  function showDiscussion() {
    if (!compact() || unregisterChat) return;
    root.dataset.codeConversation = 'open';
    win.content.inert = true;
    unregisterChat = registerMenuDismiss(() => closeDiscussion(true));
    back.focus();
  }
  on(team.echo, 'click', () => { if (compact()) closeDiscussion(); }, true);
  on(team.card, 'click', e => {
    if (compact() && e.target.closest('.cde-team-title button, button.cde-team-person')) closeDiscussion();
  }, true);
  win.bar.insertBefore(mobileTeam, win.agentBtn);

  async function surface(key) {
    if (key === 'code') { deps.active()?.view?.focus(); return; }
    try {
      const dock = await import('./cockpitWorkspace.js');
      if (closed) return;
      await page.dock();
      if (!closed && !dock.openWorkstationTab(key)) status('This surface is unavailable in this layout.', 'warn');
    } catch { status('Could not open this Workstation surface. Try again.', 'warn'); }
  }

  // The two native buttons still own navigation and session state. In
  // particular choosing Apollo never relabels a project's model as Apollo.
  function refreshTabs() {
    const native = root.classList.contains('apollo-view') ? 'apollo' : 'chat';
    for (const [id, b] of controls) {
      b.setAttribute('aria-pressed', String(id === (mode === 'native' ? native : mode)));
    }
  }

  function paintChoice() {
    if (!layout) return;
    host.dataset.codePane = mode;
    team.card.hidden = mode !== 'team';
    agent.hidden = mode !== 'agent';
    refreshTabs();
    team.schedule();
  }

  function choose(id) {
    if (!layout) return;
    if (focus) { focus = false; place(); }
    if (id === 'chat' || id === 'apollo') {
      mode = 'native';
      const button = host.querySelector(`.chat-top-bar .pan-mode-btn[data-mode="${id}"]`);
      if (button) button.click();
      else if (id === 'apollo') byId('rail-assistant')?.click();
    } else mode = id;
    if (mode === 'agent') chat.show();
    else chat.hide();
    paintChoice();
    showDiscussion();
  }

  async function openTeam() {
    if (layout) { choose('team'); return; }
    // In a floating window or on a phone the same controls fit a dialog.
    team.card.hidden = false;
    team.schedule();
    await dialog({ title: 'Team', node: team.card, buttons: [{ id: 'close', label: 'Close' }] });
    if (!closed && !layout) team.card.remove();
  }

  let unregisterDrawer;
  function closeDrawer() {
    unregisterDrawer?.();
    unregisterDrawer = null;
    delete root.dataset.codeDrawer;
    byId('ck-rail-sidebar')?.setAttribute('aria-expanded', 'false');
  }
  function toggleDrawer(force) {
    if (!layout) return;
    if (unregisterDrawer || force === false) { if (force !== true) closeDrawer(); return; }
    root.dataset.codeDrawer = 'open';
    byId('ck-rail-sidebar')?.setAttribute('aria-expanded', 'true');
    // Use the site's dismissal stack so Escape and Back peel just one layer.
    unregisterDrawer = registerMenuDismiss(() => {
      closeDrawer();
      byId('ck-rail-sidebar')?.focus();
    });
  }
  on(rail, 'click', e => {
    if (!layout) return;
    const id = e.target.closest('button')?.id;
    if (id === 'ck-rail-sidebar') { e.stopPropagation(); toggleDrawer(); }
    if (id === 'rail-chats') {
      mode = 'native';
      chat.hide();
      paintChoice();
      if (focus) { focus = false; placed(); }
      showDiscussion();
      toggleDrawer(true);
    }
    if (id === 'rail-assistant') { focus = false; mode = 'native'; chat.hide(); paintChoice(); showDiscussion(); placed(); }
  }, true);
  on(document, 'pointerdown', e => {
    if (unregisterDrawer && !e.target.closest('#sidebar, #icon-rail, .cde-discussion-title')) closeDrawer();
  }, true);
  function selectedChat() {
    if (!layout || !unregisterDrawer) return;
    closeDrawer();
    focus = false;
    mode = 'native';
    chat.hide();
    paintChoice();
    placed();
  }
  on(document, 'pantheon:session-changed', selectedChat);
  on(document, 'pantheon:session-cleared', selectedChat);
  on(byId('sidebar-toggle-btn'), 'click', e => {
    if (layout && root.hasAttribute('data-code-drawer')) { e.stopPropagation(); toggleDrawer(); }
  }, true);

  // A separate, keyboard-operable divider keeps the ordinary dock width
  // preference intact when Code is being viewed as a full page.
  const divider = makeElement('div', 'cde-conversation-resize');
  divider.tabIndex = 0;
  divider.setAttribute('role', 'separator');
  divider.setAttribute('aria-label', 'Chat width');
  divider.setAttribute('aria-orientation', 'vertical');
  function width(x) {
    const max = Math.min(innerWidth * .44, innerWidth - 654);
    const px = Math.round(Math.max(310, Math.min(max, x)));
    host.style.setProperty('--cde-discussion-width', px + 'px');
    divider.setAttribute('aria-valuenow', String(Math.round(100 * px / innerWidth)));
  }
  on(divider, 'pointerdown', e => {
    if (e.button === 0) { e.preventDefault(); divider.setPointerCapture(e.pointerId); }
  });
  on(divider, 'pointermove', e => {
    if (divider.hasPointerCapture(e.pointerId)) width(e.clientX - host.getBoundingClientRect().left);
  });
  on(divider, 'dblclick', () => host.style.removeProperty('--cde-discussion-width'));
  on(divider, 'keydown', e => {
    if (!['ArrowLeft', 'ArrowRight'].includes(e.key)) return;
    e.preventDefault();
    width(host.offsetWidth + (e.key === 'ArrowLeft' ? -24 : 24));
  });

  function leave() {
    if (!layout) return;
    layout = '';
    closeDiscussion();
    if (goal && goal.parentElement !== presence) presence.append(goal);
    if (chat.node.parentElement === agent) win.main.append(chat.node);
    discussion.remove();
    divider.remove();
    delete host.dataset.codePane;
    delete root.dataset.codeLayout;
    closeDrawer();
    byId('ck-rail-sidebar')?.removeAttribute('aria-expanded');
    delete win.modal.dataset.station;
    win.main.classList.toggle('cde-chat-on', chat.isShown());
    more.remove();
    rail?.removeAttribute('data-code-extras');
    for (const b of rail?.querySelectorAll('[data-code-tile]') || []) {
      delete b.dataset.codeTile;
      b.querySelector('.cde-tile-label')?.remove();
    }
  }

  function place() {
    frame = 0;
    if (closed) return;
    const paged = !!win.modal.dataset.paged;
    const docked = win.modal.classList.contains('ck-docked') && !!ws?.dataset.codeStation
      && !root.classList.contains('ck-ws-off');
    const wide = innerWidth >= 1024;
    head.hidden = !paged || !ws || !wide;
    focusBtn.hidden = !wide;
    if (goal) {
      if (head.hidden && goal.parentElement !== presence) presence.append(goal);
      if (!head.hidden && goal.parentElement !== head) head.insertBefore(goal, focusBtn);
      goal.hidden = !head.hidden && presence.hidden;
    }
    if (!host || !root.classList.contains('cockpit') || !(paged || (wide && docked))) { leave(); return; }
    const next = !wide ? 'compact' : !paged ? 'dock' : focus ? 'focus' : 'split';
    if (!layout) {
      mode = chat.isShown() ? 'agent' : 'native';
      if (win.layer.contains(team.card)) {
        win.layer.querySelector('[data-id="close"]')?.click();
        mode = 'team';
      }
      discussion.append(team.card);
      host.prepend(discussion);
      host.after(divider);
      agent.append(chat.node);
      win.main.classList.remove('cde-chat-on');
      for (const b of rail?.querySelectorAll('button') || []) {
        const label = RAIL[b.id] || b.getAttribute('aria-label');
        if (!label) continue;
        b.dataset.codeTile = RAIL[b.id] || ['ck-rail-sidebar', 'rail-settings'].includes(b.id) ? 'primary' : 'extra';
        const text = makeElement('span', 'cde-tile-label', label);
        text.setAttribute('aria-hidden', 'true');
        b.append(text);
      }
      more.dataset.codeTile = 'primary';
      moreText.textContent = 'More';
      more.setAttribute('aria-expanded', 'false');
      rail?.append(more);
    }
    if (layout !== next) {
      layout = next;
      // The pane choice must precede the root's layout selector: the width
      // read below otherwise resolves :not([data-code-pane="native"]) and
      // briefly hides a conversation that is meant to stay on screen.
      paintChoice();
      root.dataset.codeLayout = layout;
      if (compact()) {
        delete win.modal.dataset.station;
        if (chat.isShown()) chat.hide();
      } else {
        closeDiscussion();
        win.modal.dataset.station = layout;
      }
      const name = next === 'focus' ? 'Show chats' : 'Focus the editor';
      focusBtn.title = name;
      focusBtn.setAttribute('aria-label', name);
      focusBtn.setAttribute('aria-pressed', String(next === 'focus'));
      divider.hidden = next !== 'split';
      divider.setAttribute('aria-valuenow', String(Math.round(100 * host.offsetWidth / innerWidth)));
    }
    refreshTabs();
  }

  function placed() { if (!frame && !closed) frame = requestAnimationFrame(place); }
  function commitPlacement() {
    if (closed) return;
    cancelAnimationFrame(frame);
    place();
  }
  function sideChanged(visible) {
    unregisterFiles?.();
    unregisterFiles = null;
    autoHidden = false;
    if (narrow && visible) unregisterFiles = registerMenuDismiss(() => {
      deps.side(false);
      win.header.querySelector('.cde-side-toggle')?.focus();
    });
  }
  const size = new ResizeObserver(entries => {
    const width = entries[0]?.contentRect.width;
    if (!width || closed || narrow === (width <= 768)) return;
    narrow = width <= 768;
    if (narrow) {
      autoHidden = !win.main.classList.contains('cde-side-off');
      if (autoHidden) { deps.side(false); autoHidden = true; }
    } else {
      if (autoHidden) deps.side(true);
      sideChanged(false);
    }
  });
  size.observe(win.main);
  on(win.center, 'pointerdown', () => { if (narrow && unregisterFiles) deps.side(false); }, true);
  const observer = new MutationObserver(() => {
    if (unregisterChat && !win.layer.hidden) closeDiscussion();
    placed();
  });
  observer.observe(win.layer, { attributes: true, attributeFilter: ['hidden'] });
  if (presence) observer.observe(presence, { attributes: true, attributeFilter: ['hidden'] });
  observer.observe(win.modal, { attributes: true, attributeFilter: ['data-paged', 'class'] });
  observer.observe(root, { attributes: true, attributeFilter: ['class'] });
  if (ws) observer.observe(ws, { attributes: true, attributeFilter: ['data-code-station'] });
  on(window, 'resize', placed);
  placed();
  return {
    placed: commitPlacement, schedule: team.schedule, presence: team.presence, sideChanged, narrow: () => narrow,
    region() {
      if (mode === 'team' && layout) return ['Team', team.card];
      if (mode === 'agent' && layout) return ['Agent', agent];
      if (mode === 'native' && layout) return [root.classList.contains('apollo-view') ? 'Apollo' : 'Chat', host];
      return null;
    },
    agentShown(on) {
      if (!layout) return;
      win.main.classList.remove('cde-chat-on');
      if (on) { mode = 'agent'; focus = false; placed(); showDiscussion(); }
      else if (mode === 'agent') { mode = 'native'; if (compact()) closeDiscussion(true); }
      paintChoice();
    },
    destroy() {
      closed = true;
      ac.abort();
      observer.disconnect();
      size.disconnect();
      unregisterFiles?.();
      cancelAnimationFrame(frame);
      leave();
      host?.style.removeProperty('--cde-discussion-width');
      team.destroy();
    },
  };
}
