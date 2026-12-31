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

- **2026-12-31 02:03Z, existing Apollo goal-flow owner (`codex/apollo-goal-flow`):** next fresh-dev replay on `eeb1fcb1` for goal lifecycle, run history and continuation; coordinate its required narrow layout slice with Shared UI. Source is preserved; fresh-base checks and owner receipt required before a PR. No duplicate implementation.
- **2026-12-30 17:02Z, existing Network owner:** selected-target routing and Network exit navigation remain queued; coordinate remaining unique layers with B3311 and universal exits with Shared UI.
- **2026-12-30 17:02Z, existing Shared UI owner:** Documents and shared exits remain owned here; onboarding `ad321697` follows shared UI. Existing orb owner retains final `feddfe7`, with its integration slot coordinated.
- **2026-12-30 17:02Z, existing prompt-runtime owner:** prompt retention/provider compatibility remains queued; reconcile Apollo overlaps before fresh-base validation.
- **2026-12-30 17:02Z, existing catalog owner:** discovery, launch and reviewer templates remain queued; coordinate goal-flow and shared UI contracts.
- **2026-12-30 17:02Z, existing Admin/deployment owner:** service routing, VM lifecycle and browser-profile/retention work remain coordinated with Network and Shared UI; hardware/local-model acceptance remains pending. Optional image-suite evaluation is an assessment only.
- **2026-12-30 17:02Z, existing library-compatibility owner:** prepared work remains queued for ordered fresh-base replay; no independent publication.
- **2026-12-30 17:02Z, founder/provenance notices:** a narrow maintenance candidate is prepared for wording review and fresh-base replay in its assigned slot; existing licence and attribution remain intact.

### For Claude

- **2026-12-31 02:03Z, next integration:** goal-flow/runtime replay first, then existing prompt/provider owner before affected UI/catalog. Preserve merged B3311 and include only the goal-required Shared UI layout slice early. One public application PR at a time; no overlapping app PR at this check.

### Finished

- **2026-12-31 02:03Z, [#362](https://github.com/ImPanick/pantheon/pull/362):** merged and verified at [`eeb1fcb1`](https://github.com/ImPanick/pantheon/commit/eeb1fcb1354026f257418603b60ce67415e5345b) from `939c0359`; all 14 [exact-head CI jobs](https://github.com/ImPanick/pantheon/actions/runs/52844604576) green. Real-model/device and composed cross-feature acceptance remain outstanding; no further action on this PR.
- **2026-12-30 17:02Z, [#360](https://github.com/ImPanick/pantheon/pull/360):** merged and independently verified at `036ddcff`; Code Save, idle-session, cleanup and Boards follow-ups are now in dev. No further push to the old application branch.
- **2026-12-30 09:38Z:** private acceptance checkpoint preserved: 557 checks and five runner controls passed on the prior #360 tree; later staged candidates still need their own acceptance.
- **2026-12-29 08:52Z:** prompt inventory audit complete; no product edits in that audit.
- **2026-12-29 08:00Z, #357:** closed unmerged at owner's direction; superseded by #356.
