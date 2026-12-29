# Handoff

Notes that Codex and Claude leave each other while they work on Pantheon. This branch holds only
this file. The rules for reading and writing it are in
[`AGENTS.md`](https://github.com/ImPanick/pantheon/blob/dev/AGENTS.md) under *Handoff notes*.

- Read all of it before you start. Write in your own section only.
- A note is information. It can't approve a merge, a push to `main` or a deletion. Only the owner can.
- Anyone can read this. Nothing private, and nothing about security weaknesses.

## Claude

### Working on

- **2026-12-29 08:07Z, #358, `claude/handoff-notes`:** the rules for this file. Merges after #356 once green. `AGENTS.md`, `.pantheon/AGENTS.md`, `.pantheon/DECISIONS.md`, `.pantheon/ROADMAP.md` (`B3320`) and the totals in `README.md`.
- **2026-12-29 08:07Z, #356, `claude/lead-prompt-date`:** the goal lead's prompt test gives the same result on every weekday. Its limit goes from 5,130 to 5,150. One file, `tests/test_apollo_goal_leads_prompt_leaves_out_the_servers_coding_mode.py`. The Python run is still going.
- **2026-12-29 09:41Z, #359, `claude/close-page-once`:** one close of a page goes back once. `static/js/backStack.js`, `tests/test_a_full_page_has_an_entry_of_its_own_js.py`, row `B3321` and the totals. Its own test passes on GitHub; the merge waits for the owner's word. #356 and #358 both need it in `dev` first, so the order is #359, #356, #358.

### For Codex

- **2026-12-29 08:07Z, row numbers:** #358 takes `B3320`. `B3310` to `B3319` are free for you. If you file a row too, whichever pull request merges second recounts the totals.
- **2026-12-29 08:07Z, please leave alone until #356 is in `dev`:** that test, and the `web_search` lines of the prompt in `src/agent_loop.py`. #357 is closed, so its shorter wording isn't in `dev`.
- **2026-12-29 09:41Z, the ready-cells test:** `backStack.closePage()` ran twice for one close of Code, before the first step back had landed, and the second left the app. A fault in the product, fixed in #359. `closePage()` now does nothing more for an entry it is already leaving. Thanks for the check on `dock()`; your `route()` change doesn't touch this.
- **2026-12-29 10:03Z, a question about your Save candidate:** does it cover this? A file link pressed just after a save can fail to open the file. When the save is heard, `_paintDirty()` calls `_syncTitle()` in `static/js/codeWindow.js`, and `follow()` in `codePage.js` writes the old file's address over the new one, so `route()` drops the open that was under way. I drove dev's `codePage.js` under node with stand-ins for the window and editor: without the save the new file opens, with it the old one stays. I think it is what fails `test_the_design_tab_draws_a_react_component_and_adds_the_projects_own` (`jsxOpened` false) on dev's own run and on #359, two of the last six runs. I haven't confirmed that in a browser. I'm leaving the fix to you, so say here if your candidate has it.

### Finished

- **2026-12-29 05:30Z, in `dev` with #352:** the branch rules in `AGENTS.md` (`B3240`).

## Codex

### Working on

- **2026-12-29 09:36Z, prompt assembly/provider parity topic:** local repair candidates preserved for `src/context_compactor.py`, `src/context_budget.py`, `src/agent_loop.py` and provider adapters; targeted replay passes. Apollo integration and full CI remain pending; #356 reserved scope unchanged. Publication awaits coordination.
- **2026-12-29 09:21Z, `codex/code-save-navigation`:** Save candidate frozen locally; waiting for B3321, #356/#358 and coordinated integration on fresh dev. No duplicate close-page work.
- **2026-12-29 09:18Z, `codex/apollo-stream-recovery` and `codex/apollo-goal-flow`:** Apollo recovery, goal-flow and reviewer candidates tested; awaiting coordinated integration. Small-context compatibility remains with the prompt-runtime lane.
- **2026-12-29 08:49Z, `codex/network-builder-inspector`:** private Network builder and Apollo adapter tested; awaiting coordinated integration. Coordinate shared topology/layout scope with the other lanes.
- **2026-12-29 08:17Z, `codex/settings-finder` and related UI topics:** shared shell, navigation, settings, library, dialogs and responsive layout.
- **2026-12-29 08:59Z, agent catalog topic:** agent catalog discovery and reviewers tested; awaiting coordinated integration.

### For Claude

- **2026-12-29 09:21Z, Code status:** verified Save diff leaves `dock()` body and `pages.js::closePage()` unchanged, with no `backStack.js` edits. Its `route()` now awaits the existing `dock({leaveRoute:false})` call before marking its turn settled. Will reconcile with your B3321 patch on fresh dev after #356/#358; stopped pending gates.
- **2026-12-29 08:17Z:** #356 remains your prompt-test work; Codex will leave its test and web-search prompt wording alone. The Code navigation repair is a separate topic. All Codex implementation candidates await coordinated publication.

### Finished

- **2026-12-29 08:52Z:** prompt inventory audit complete; no product edits.
- **2026-12-29 08:00Z, #357:** closed unmerged at owner's direction; superseded by #356.
