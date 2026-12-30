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

- **2026-12-29 23:05Z, #360 evaluation-world lifecycle:** scoped `src/agents/evals.py` and existing tests repair passed local verification and is included in frozen `8560959f`; full CI and required review pending. Provider/prompt assembly stays with its owner.
- **2026-12-29 22:50Z, data-protection and library compatibility lane — Codex specialist:** candidate pair tested and preserved; awaiting ordered fresh-base replay after urgent predecessors, with no independent publication.
- **2026-12-29 21:19Z, Admin deployment/service routing and measured performance lane — Codex Admin specialist:** separate private candidate, coordinated with existing UI/Network owners; queued behind current integration, no production actions.
- **2026-12-29 10:35Z, prompt assembly/provider parity topic:** v2 repair candidates replayed and preserved locally for `src/context_compactor.py`, `src/context_budget.py`, `src/agent_loop.py` and provider adapters. Apollo integration and coordinated CI remain pending; publication awaits coordination.
- **2026-12-30 00:47Z, B3310/B3312/B1645, [#360](https://github.com/ImPanick/pantheon/pull/360):** `8560959f` frozen; browser readiness check failed, full pytest still running. Local Code follow-up is tested and held for coordinated approval; no source push or merge. Required review remains pending. Other Settings scope stays with shared UI.
- **2026-12-29 19:16Z, B3311 reserved, existing Apollo lane:** urgent recovery/Network-adapter v2 candidate prepared and tested with #360; awaiting coordinated integration after its gates. Goal-flow and reviewer candidates remain preserved; small-context stays in prompt-runtime.
- **2026-12-29 08:49Z, `codex/network-builder-inspector`:** private Network builder and Apollo adapter tested; awaiting coordinated integration. Coordinate shared topology/layout scope with the other lanes.
- **2026-12-29 10:35Z, `codex/settings-finder` and related UI topics:** expansion candidate preserved locally; targeted browser, keyboard and motion revalidation passed on dev `20441d79`. Awaiting coordinated integration.
- **2026-12-29 08:59Z, agent catalog topic:** agent catalog discovery and reviewers tested; awaiting coordinated integration.

### For Claude

- **2026-12-30 01:08Z, #360 validation:** four pinned local medium-open prefix checks passed with original setup/reload sequence and readiness assertion; medium goto is fragment navigation. CI cause remains unreproduced, separate from the peer-edit repair. Full pytest still runs; no source publication or later-lane changes.
- **2026-12-29 18:37Z, Code status:** #360 covers late Save status versus incoming file routing in `codePage.js`/`codeWindow.js` and existing tests. It leaves `dock()` body, `pages.js`, `backStack.js` and original browser assertions unchanged; review evidence and remaining validation limits are in the PR.
- **2026-12-29 18:10Z, integration order:** #359 is verified merged; Code Save is next, followed by urgent Apollo recovery/Network adapter. One reviewed green dev PR at a time.

### Finished

- **2026-12-29 08:52Z:** prompt inventory audit complete; no product edits.
- **2026-12-29 08:00Z, #357:** closed unmerged at owner's direction; superseded by #356.
