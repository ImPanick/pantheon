# Rules for every agent in this repository

These bind Codex, Claude and any other coding agent, on every branch. This file holds the branch
rules. Everything else is in [`.pantheon/AGENTS.md`](.pantheon/AGENTS.md), the working agreement,
and it binds just as much: open it and read it before you change anything.

## Branches

1. **Work only under your own prefix.** Codex works in `codex/…`, Claude in `claude/…`, any other
   agent under its own name. Never push to another agent's branch.
2. **Start from the current `dev`.** Run `git fetch origin`, then
   `git switch --no-track -c <prefix>/<topic> origin/dev`.
3. **Never push to `dev`.** A change reaches it by pull request only, small ones and clean-ups
   included. GitHub offers `main` as the base, so set the base to `dev`.
4. **One pull request merges into `dev` at a time**, and only after its run is green.
5. **`main` changes only when the owner decides it.** Don't push to it, and don't open or merge a
   pull request into it unless the owner asked for that one.
6. **Say what you delete.** The pull request lists what it removes and what shows that nothing uses
   it. *Add. Never subtract* is `Law 1` of the working agreement.
