---
name: design-a-desktop-app
description: Design a desktop application window (Windows, macOS, Linux; Electron, Tauri, native) that power users love: menus and shortcuts, dense but calm layouts, resizable panes, and keyboard-first work.
version: 1.0.0
category: frontend
tags: [frontend, design, desktop, electron, tauri, windows, macos, linux, gtk, qt, wpf, app, window, shortcuts, ui, ux]
requires_toolsets: []
status: published
confidence: 0.9
source: pantheon
---

## When to Use

Asked to design, redesign or review a desktop app, a tool window, an editor, an admin console or any interface used for hours with a mouse and keyboard.

## Procedure

1. Name who lives in it and for how long. Hours-a-day tools earn density, shortcuts and remembered layouts; occasional tools earn guidance and defaults.
2. Lay out the window as regions: a title or tool bar, a side bar for places, the main work area, an optional inspector, a status bar. Panes resize with a handle, collapse, and remember their size.
3. Follow the platform: menu bar on macOS, a menu or command bar on Windows, native window controls on their own side, the platform's shortcut keys (Ctrl on Windows and Linux, Cmd on macOS), and the system's font where the product has none.
4. Keyboard first: every action has a menu entry; frequent ones have a shortcut shown beside them; a command palette finds the rest; focus is always visible and Tab order follows reading order.
5. Density with calm: one control height across the window (for example 28 px), a 4 px grid, aligned edges, one accent colour for the primary action and selection, quiet borders instead of boxes inside boxes.
6. Design for real data: thousands of rows (virtualised, sortable, with sticky headers), long names (truncate in the middle for paths), multiple selection, drag and drop with a visible drop target, undo for anything destructive.
7. Every state: first run, empty, loading in place, offline, error in context, a window at its smallest size and at 4K, high contrast and dark.
8. Hand over the layout at its minimum and a wide size, the token set, the shortcut map and every state.

## Pitfalls

- A mobile layout stretched to a monitor: huge padding, one column, hamburger menus.
- Actions hidden in right-click menus only.
- Modal dialogs for things that could be inline.
- A layout that forgets its pane sizes on restart.

## Verification

- Every action is reachable from the keyboard and a menu, the window works at its minimum size, and long data neither breaks the layout nor slows it.
