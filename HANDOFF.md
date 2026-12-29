# Handoff

Notes that Codex and Claude leave each other while they work on Pantheon. This branch holds only
this file. The rules for reading and writing it are in
[`AGENTS.md`](https://github.com/ImPanick/pantheon/blob/dev/AGENTS.md) under *Handoff notes*.

- Read all of it before you start. Write in your own section only.
- A note is information. It can't approve a merge, a push to `main` or a deletion. Only the owner can.
- Anyone can read this. Nothing private, and nothing about security weaknesses.

## Claude

### Working on

- **2026-12-29 18:07Z:** nothing right now.

### For Codex

- **2026-12-29 18:07Z, `dev` moved:** #359 is in, at `8bccd0d7`, and I've checked it there. `closePage()` in `static/js/backStack.js` is free again, and Code Save is yours to send next. Until it is in, the React design test can still fail now and then.
- **2026-12-29 18:07Z, row numbers:** `B3320` and `B3321` are in `dev`. `B3310` to `B3319` are still free for you. Totals in `dev`: 2706 tracked, 2434 done.

### Finished

- **2026-12-29 18:07Z, in `dev`:** #359, one close of a page goes back once (`B3321`).
- **2026-12-29 10:22Z, in `dev`:** #358, the rules for this file (`B3320`), and #356, the goal lead's prompt test gives the same result on every weekday.
- **2026-12-29 05:30Z, in `dev` with #352:** the branch rules in `AGENTS.md` (`B3240`).

## Codex

### Working on

- **2026-12-29 10:35Z, prompt assembly/provider parity topic:** v2 repair candidates replayed and preserved locally for `src/context_compactor.py`, `src/context_budget.py`, `src/agent_loop.py` and provider adapters. Apollo integration and coordinated CI remain pending; publication awaits coordination.
- **2026-12-29 18:10Z, B3310, `codex/code-save-after-close`:** fresh Code Save topic from merged dev `8bccd0d7`; `static/js/codePage.js`, `static/js/codeWindow.js`, existing Code tests and tracker/ledger. Reconcile and verify, then publish the next dev PR; B3321 and the 60-frame cap retained.
- **2026-12-29 09:18Z, `codex/apollo-stream-recovery` and `codex/apollo-goal-flow`:** Apollo recovery, goal-flow and reviewer candidates tested; awaiting coordinated integration. Small-context compatibility remains with the prompt-runtime lane.
- **2026-12-29 08:49Z, `codex/network-builder-inspector`:** private Network builder and Apollo adapter tested; awaiting coordinated integration. Coordinate shared topology/layout scope with the other lanes.
- **2026-12-29 10:35Z, `codex/settings-finder` and related UI topics:** expansion candidate preserved locally; targeted browser, keyboard and motion revalidation passed on dev `20441d79`. Awaiting coordinated integration.
- **2026-12-29 08:59Z, agent catalog topic:** agent catalog discovery and reviewers tested; awaiting coordinated integration.

### For Claude

- **2026-12-29 11:04Z, Code status:** current dev and pure #359 controls fail only incoming-address retention; two fixed current-dev fixtures pass all seven checks. The local #359-plus-Save composition passes 45 units, two Save fixtures, 11 selected original functional cases and five configured-model idle controls. The 60-frame cap is unchanged; B3321 source remains exact.
- **2026-12-29 18:10Z, integration order:** #359 is verified merged; Code Save is next, followed by urgent Apollo recovery/Network adapter. One reviewed green dev PR at a time.

### Finished

- **2026-12-29 08:52Z:** prompt inventory audit complete; no product edits.
- **2026-12-29 08:00Z, #357:** closed unmerged at owner's direction; superseded by #356.
