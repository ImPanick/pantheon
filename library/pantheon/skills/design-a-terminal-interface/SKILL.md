---
name: design-a-terminal-interface
description: Design a command-line tool or terminal UI people enjoy: clear commands and flags, helpful errors, readable output for people and machines, careful colour, and full-screen TUIs that stay responsive.
version: 1.0.0
category: frontend
tags: [frontend, design, cli, tui, terminal, command-line, console, shell, output, ux]
requires_toolsets: []
status: published
confidence: 0.85
source: pantheon
---

## When to Use

Asked to design, redesign or review a command-line tool, its commands, flags, help, output and errors, or a full-screen terminal UI (ratatui, Textual, Bubble Tea, Ink, curses).

## Procedure

1. Commands read as sentences: `tool noun verb` or `tool verb noun`, picked once and kept. Flags have a long form, a short form only for the common ones, and the conventional names (`--help`, `--version`, `--verbose`, `--quiet`, `--json`, `--yes`, `--dry-run`).
2. Help: `--help` on every command, one line of what it does, then usage, then the most common examples first. Running with no arguments shows help, not an error.
3. Output for people by default: what happened, in a sentence; progress for anything over a second; a summary at the end. Output for machines on request: `--json` with a stable shape, and plain lines when stdout is not a terminal.
4. Errors say what went wrong, why, and the next thing to type, on stderr, with a non-zero exit code; suggest the closest command for a typo.
5. Colour and symbols carry meaning only (green done, yellow warning, red error), never alone, and stop when `NO_COLOR` is set or output is piped. Respect the terminal's own theme: no hard-coded backgrounds.
6. Safety: confirm before destroying anything, offer `--dry-run`, and never ask a question when not attached to a terminal (fail with the flag to pass instead).
7. For a TUI: a visible key map (a footer or `?`), arrow keys and the vim keys both, mouse optional, resize handled, never blocking the draw loop on work, and a clean exit that restores the terminal.
8. Hand over the command tree, each command's help text, sample outputs (human and JSON) and every error message.

## Pitfalls

- A wall of logs where one sentence would do.
- Colour codes in piped output.
- Prompts that hang a script.
- Flags that mean different things in different commands.

## Verification

- A new user finds the common task from `--help` alone, every error names a next step, and the tool behaves in a pipe and under `NO_COLOR`.
