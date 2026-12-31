// SPDX-License-Identifier: AGPL-3.0-or-later
// The /tour chapter list and its presentation. _tourSession owns movement,
// cancellation and completion for this tour just as it does for a tool tour.
import { TOOL_VISIBILITY, onToolVisibilityApplied, toolShown, toolVisibilityState, viewerIsAdmin } from './ui_visibility.js';
import { ROOM_NAMES } from './workbench/rooms.js';
import modelsModule from './models.js?v=20260715startupcalm2';
import uiModule from './ui.js';

function chapters() {
  const state = toolVisibilityState();
  // A missing status or feature response is not an affirmative permission.
  // Keep the core tour usable offline and ask the registry again on replay.
  const known = typeof state.isAdmin === 'boolean' && (state.isAdmin || !!state.privileges) &&
    Object.values(TOOL_VISIBILITY).some(def => def.feature && typeof state.features?.[def.feature] === 'boolean');
  const admin = known && viewerIsAdmin();
  const permitted = key => known && (admin || state.privileges?.[key] === true);
  const shown = key => {
    // The registry allows still-loading columns while painting the shell.
    // Wait for affirmative values before teaching a restricted action.
    const def = TOOL_VISIBILITY[key];
    return known && def && toolShown(key) &&
      (!def.feature || state.features[def.feature] === true) &&
      (!def.privilege || permitted(def.privilege));
  };
  const workstation = permitted('can_use_workstation');
  const listed = modelsModule.getCachedItems().some(row => row?.url && (row.models?.length || row.models_extra?.length));
  const intro = [{
    title: 'Find your way', path: 'Pantheon · Quick tour', sel: '#welcome-tour, #set-start-tour',
    text: known
      ? 'Pick a topic or follow the highlights. This tour leaves your chat, settings and machines as they are. Skip any time and return with /tour.'
      : 'Some access details are unavailable. You can still explore chat. Reopen /tour after your settings load to see the tools available to you.',
  }];
  const topics = [];
  const add = (title, path, sel, text) => topics.push({ title, path, sel, text });

  add('New chat', 'Sidebar · New chat', '#sidebar-new-chat-btn, #rail-new-session, #hamburger-btn',
    'Start a separate chat when the topic changes. Return to a conversation from the sidebar. Type /help in the message box to see commands.');
  if (shown('web')) {
    add('Web search', 'Chat · Web search', '#web-toggle-btn, #turn-chip',
      'Use Web search for current information. Check the search terms for sensitive details before sending. Check the sources in the reply.');
  }
  add('Confidentiality', 'Chat · Before sharing', '#chat-label-banner, #sidebar-new-labeled-chat-btn',
    'Check the model and destination before sharing private data. For a labeled chat, read the policy banner. A label does not make an external provider local.');
  if (permitted('can_use_agent')) {
    add('Review a request', 'Chat · Approvals', '[data-cell="approval"], #turn-chip',
      'Read the action, destination and files in each request. If the scope is wrong, decline and ask for a smaller step. Only approve actions you understand.');
  }
  if (shown('assistant')) {
    add('Apollo', 'Apollo · Goals', '#pan-mode-switch [data-mode="apollo"], #rail-assistant, #tool-assistant-btn',
      'Give Apollo an outcome, constraints and a way to tell when it is done. Open the goal to review progress and respond when it needs a decision.');
  }
  if (shown('boards')) {
    add('Boards', 'Boards · Cards', '#rail-boards, #tool-boards-btn, #hamburger-btn',
      'Open a board to see work by stage. Open a card for its details and next action. If you have no boards, start with one project.');
  }
  if (shown('agents') && permitted('can_use_agent')) {
    add('Agent catalog', 'Agents · Search', '#rail-agents, #tool-agents-btn, #hamburger-btn',
      'Search by the job you need done. Inspect a template’s tools and permissions first. “Try it once” starts a run. Review the schedule before choosing recurring work.');
  }
  if (shown('network')) {
    add('Network', 'Network · Map', '#rail-network, #tool-network-btn, #hamburger-btn',
      'Select a machine to inspect its details and links. An empty map has no machines to show yet. A place on the map does not grant access to the host.');
  }
  if (shown('library')) {
    add('Documents', 'Library · Documents', '#rail-archive, #tool-library-btn, #hamburger-btn',
      'Find a draft in Documents or create one in the Library. Use Archive to find work you put away. Check what the document contains before attaching it to chat.');
  }
  if (workstation) {
    add('Workstation', 'Settings · Workstation', '[data-settings-tab="workstation"], [data-cell="workstation"], #rail-settings, #hamburger-btn',
      'Check the workstation status before opening its screen. If it is off or unavailable, the status explains what to do next. This tour never powers it on.');
    if (shown('code')) {
      add('Code', 'Code · Project', '#rail-code, #tool-code-btn, #hamburger-btn',
        'Open a workstation project, select a file and review your changes before saving. If the project list is empty, check the workstation and the folder you selected.');
    }
  }
  if (permitted('can_use_browser')) {
    add('Browser', 'More tools · Browser', '[data-open-agent-browser], #overflow-plus-btn',
      'Open the browser view to see the current page. Check the address before entering information or handing over control. If a session is unavailable, follow the status shown there.');
  }
  if (workstation) {
    add('Mobile Emulator', 'More tools · Mobile Emulator', '[data-open-phone], #overflow-plus-btn',
      'Check the runtime shown for the device. Android can run apps when installed and available. A browser preview displays mobile websites only.');
  }
  if (shown('workbench')) {
    add('Connections', 'Workbench · ' + ROOM_NAMES.integrations, '#rail-workbench, #tool-workbench-btn, #hamburger-btn',
      'See which integrations are available to you. Check the account and permissions before linking a service. Enter secrets only in the connection form.');
  }
  if (admin) {
    add('Admin settings', 'Settings · Add Models', '[data-settings-tab="services"], #rail-settings, #user-bar-settings, #hamburger-btn',
      'Review the endpoint and the models it offers before changing AI Defaults. Check who a change affects. The tour never saves a setting or tests a connection.');
  }
  return {
    intro, topics,
    modelHint: listed
      ? 'Check which model will receive your message. A listed model may still be offline. If a reply fails, check the selected provider before retrying.'
      : admin
        ? 'No model list is available here yet. Check Add Models in Settings or retry the picker. You can finish the tour without a model.'
        : 'Use the picker to see your available models. If the list is empty, check with the person who manages this workspace. You can tour without a model.',
    modeHint: permitted('can_use_agent')
      ? 'Chat is for conversation. Agent can use tools you have access to. Open the mode control to check what the next message can do.'
      : 'Check the current mode before sending. Tool access depends on your account and the workspace settings.',
  };
}

// An open guide must not outlive the permissions it describes. Register a
// single hook in the visibility registry, not one for each replay.
let active = null;
onToolVisibilityApplied(() => {
  if (active && active.signature !== signature(chapters())) active.cancel();
});
function signature(data) {
  return JSON.stringify([data.intro[0].text, data.modeHint, data.topics.map(t => t.title)]);
}

export function productGuide(opener) {
  const data = chapters();
  const signal = new AbortController();
  let finish, current, pick, next, back, frame = 0;
  let marked = null;
  let leaving = false;
  const cancel = () => {
    leaving = true;
    window.cancelActiveTour?.('guide-left');
  };
  const session = { signature: signature(data), cancel };
  const listen = (el, name, fn, capture = false) =>
    el.addEventListener(name, fn, { signal: signal.signal, capture });
  const unmark = () => {
    marked?.classList.remove('tour-anchor');
    marked = null;
  };

  function bind(card, steps) {
    active = session;
    card.className = 'tour-guide';
    card.setAttribute('aria-labelledby', 'tour-title');
    card.setAttribute('aria-describedby', 'tour-description');
    card.firstElementChild.innerHTML =
      '<div class="tour-head"><span>Pantheon tour</span><span class="tour-count"></span></div>' +
      '<progress aria-label="Tour progress"></progress>' +
      '<div class="tour-copy" aria-live="polite" aria-atomic="true">' +
        '<h2 id="tour-title"></h2><p id="tour-description" class="tour-text"></p>' +
        '<p class="tour-path"></p></div>' +
      '<label class="tour-jump">Jump to<select aria-label="Jump to topic"></select></label>' +
      '<div class="tour-nav"><button type="button" data-act="skip">Skip tour</button>' +
        '<button type="button" data-act="back">Back</button>' +
        '<button type="button" data-act="next">Next</button></div>';
    pick = card.querySelector('select');
    steps.forEach((step, i) => pick.add(new Option(step.title, String(i))));
    next = card.querySelector('[data-act="next"]');
    back = card.querySelector('[data-act="back"]');
    listen(pick, 'change', () => finish({ jump: pick.selectedIndex }));
    listen(card, 'click', e => {
      const action = e.target.closest('button')?.dataset.act;
      if (action) finish(action);
      else if (e.target === card) {
        const r = card.getBoundingClientRect();
        if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) finish('skip');
      }
    });
    listen(card, 'cancel', e => { e.preventDefault(); finish('skip'); });
    listen(window, 'keydown', e => {
      if (!card.open || e.ctrlKey || e.metaKey || e.altKey || e.isComposing) return;
      if (e.key === 'Tab') {
        if (e.shiftKey && e.target === pick) { e.preventDefault(); next.focus(); }
        else if (!e.shiftKey && e.target === next) { e.preventDefault(); pick.focus(); }
        e.stopImmediatePropagation();
        return;
      }
      if (e.key === 'Escape') {
        // The native select handles its own popup before dialog cancellation.
        e.stopImmediatePropagation();
        if (e.target !== pick) { e.preventDefault(); finish('skip'); }
      } else if (e.target !== pick && (e.key === 'ArrowRight' || e.key === 'ArrowLeft')) {
        e.preventDefault();
        e.stopImmediatePropagation();
        if (e.key === 'ArrowRight') finish('next');
        else if (!back.disabled) finish('back');
      }
    }, true);
    for (const name of ['popstate', 'hashchange', 'pagehide']) listen(window, name, cancel);
    listen(document, 'pantheon:address', cancel);
    const resize = () => {
      if (!frame) frame = requestAnimationFrame(() => { frame = 0; place(card); });
    };
    listen(window, 'resize', resize);
    if (window.visualViewport) listen(window.visualViewport, 'resize', resize);
  }

  function place(card) {
    unmark();
    const gap = 14, edge = 10;
    const w = window.innerWidth, h = window.innerHeight;
    const box = card.getBoundingClientRect();
    let x = (w - box.width) / 2, y = (h - box.height) / 2;
    // Never scroll a page behind the guide or point through a different
    // window. If the control is tucked away, just show its path.
    const origin = opener?.closest('.modal');
    for (const target of current) {
      if (!target.isConnected || (origin && !origin.contains(target)) ||
          (target.checkVisibility && !target.checkVisibility({ opacityProperty: true, visibilityProperty: true })) ||
          target.closest('[inert], [aria-hidden="true"], .hidden, .modal-minimized')) continue;
      const r = target.getBoundingClientRect();
      if (!r.width || !r.height || r.top < 0 || r.left < 0 || r.right > w || r.bottom > h) continue;
      if (r.bottom + gap + box.height <= h - edge) y = r.bottom + gap;
      else if (r.top - gap - box.height >= edge) y = r.top - gap - box.height;
      else if (r.right + gap + box.width <= w - edge) x = r.right + gap;
      else if (r.left - gap - box.width >= edge) x = r.left - gap - box.width;
      else continue;
      if (x === (w - box.width) / 2) {
        x = Math.min(w - edge - box.width, r.left + (r.width - box.width) / 2);
      }
      marked = target;
      marked.classList.add('tour-anchor');
      break;
    }
    card.style.left = Math.round(Math.max(edge, x)) + 'px';
    card.style.top = Math.round(Math.max(edge, y)) + 'px';
  }

  function present(card, step, nav, targets, done) {
    if (!pick) bind(card, nav.steps);
    finish = done;
    current = targets;
    const count = nav.index + 1;
    card.querySelector('.tour-count').textContent = count + ' of ' + nav.steps.length;
    const progress = card.querySelector('progress');
    progress.max = nav.steps.length;
    progress.value = count;
    card.querySelector('h2').textContent = step.title;
    card.querySelector('.tour-text').textContent = step.text;
    card.querySelector('.tour-path').textContent = step.path;
    pick.selectedIndex = nav.index;
    const backFocused = document.activeElement === back;
    back.disabled = nav.isFirst;
    next.textContent = nav.isLast ? 'Done' : 'Next';
    if (!card.open) {
      next.autofocus = true;
      card.showModal();
      next.focus({ preventScroll: true });
    } else if (backFocused && nav.isFirst) next.focus({ preventScroll: true });
    card.scrollTop = 0;
    place(card);
    card.classList.add('tour-fade-in');
  }

  function close(card) {
    signal.abort();
    if (frame) cancelAnimationFrame(frame);
    unmark();
    if (active === session) active = null;
    const restore = card.contains(document.activeElement) || document.activeElement === document.body;
    if (card.open) card.close();
    if (restore && !leaving && opener?.isConnected && opener.getClientRects().length) opener.focus({ preventScroll: true });
  }
  return { ...data, guide: { present, close }, finish: () => uiModule.showToast('Tour complete. Replay with /tour.') };
}
