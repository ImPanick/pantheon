// SPDX-License-Identifier: AGPL-3.0-or-later
import { bindMenuDismiss } from '../escMenuStack.js';
import { anchorFloat } from '../floatPlace.js';
import { handlePickerKeydown } from '../pickerKeys.js';

// Both Settings pickers mirror a real select. Moving through the list must
// never dispatch change: Search saves on change and some model choices
// switch sign-in methods. Only an explicit pick reaches that existing path.
export function bindProviderPicker(button, menu, select, label, redraw) {
  const item = '.adm-provider-item';
  const rows = () => Array.from(menu.querySelectorAll(item));
  let close = null;

  button.setAttribute('aria-controls', menu.id);
  button.setAttribute('aria-haspopup', 'listbox');
  button.setAttribute('aria-expanded', 'false');
  menu.setAttribute('role', 'listbox');
  menu.setAttribute('aria-label', label);

  function focusRow(row) {
    if (!row) return;
    row.focus({ preventScroll: true });
    row.scrollIntoView({ block: 'nearest' });
  }

  function open() {
    if (close) return;
    const options = rows();
    if (!options.length) return;
    const selected = options.find(row => row.dataset.value === select.value);
    const active = selected || options[0];
    // Both menus fill the picker's padding box. Read it before showing
    // the rows to avoid laying out a second, unlifted copy of the list.
    const width = menu.parentElement.clientWidth;
    const previousWidth = menu.style.width;
    if (width) menu.style.width = width + 'px';
    for (const option of options) {
      if (!option.hasAttribute('tabindex')) option.tabIndex = -1;
      const picked = String(option === selected);
      if (option.getAttribute('aria-selected') !== picked) option.setAttribute('aria-selected', picked);
      option.classList.toggle('kb-active', option === active);
    }
    button.setAttribute('aria-expanded', 'true');
    menu.classList.remove('hidden');
    // Focus inside before binding. The listbox uses pickerKeys' roving
    // focus, while bindMenuDismiss owns outside clicks, Escape and Back.
    const placement = anchorFloat(button, menu, { align: 'start', keepWidth: !width });
    focusRow(active);
    close = bindMenuDismiss(menu, () => {
      const restore = menu.contains(document.activeElement);
      close = null;
      placement.release();
      menu.style.width = previousWidth;
      menu.classList.add('hidden');
      button.setAttribute('aria-expanded', 'false');
      if (restore) button.focus({ preventScroll: true });
    }, event => !menu.contains(event.target) && !button.contains(event.target));
  }

  button.addEventListener('click', event => {
    event.stopPropagation();
    if (close) close(); else open();
  });
  button.addEventListener('keydown', event => {
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
    event.preventDefault();
    open();
  });
  menu.addEventListener('keydown', event => {
    if (!close || event.isComposing) return;
    if (event.key === 'Tab') { close(); return; }
    if (event.key === 'Home' || event.key === 'End') {
      event.preventDefault();
      const options = rows();
      const row = options[event.key === 'Home' ? 0 : options.length - 1];
      for (const option of options) option.classList.toggle('kb-active', option === row);
      focusRow(row);
      return;
    }
    handlePickerKeydown(event, menu, item, close, { roving: true });
  });
  menu.addEventListener('click', event => {
    const option = event.target.closest(item);
    if (!close || !option || !menu.contains(option)) return;
    close();
    select.value = option.dataset.value;
    select.dispatchEvent(new Event('change', { bubbles: true }));
    redraw();
  });
}
