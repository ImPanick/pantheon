# DECISIONS — settled, with the reasoning that settled them

Recorded so no agent re-litigates them and no reviewer flags them as oversights.
Each entry names what was decided, what it costs, and what would reopen it.

---

## D-2026-08-26-07 · Identity, roles, and the RBAC clean-up

*Written 2026-08-28. The call was made on 2026-08-26 and never recorded — thirteen `P11` rows
have been resting on one subordinate clause inside D-2026-08-26-04, an entry whose stated job is
to list what a change **voids**. `rbac` and `keycloak` both returned zero hits in this file.*

**Decided:** Pantheon plans for real infrastructure. In the owner's words: *"we should probably
plan around someone potentially scaling into actual real infrastructure, OIDC/SSO Support etc…
BYO software (self hosted keycloak/zitadel as an example, and more…)"* and *"this is going to
need some extensive RBAC cleaning and establishment."*

**Identity.**

- **OIDC Authorization Code + PKCE**, discovered from the provider's `.well-known` document.
  Not a bespoke integration per provider.
- **Bring your own provider.** Self-hosted Keycloak and Zitadel are the reference cases because
  they are what a person running this on their own hardware would actually reach for. Anything
  that serves a standard discovery document should work; nothing is hard-coded to a vendor.
- **Local auth stays, alongside.** Not replaced. A single operator on a LAN must never be forced
  to stand up an identity provider to log in — that is the deployment this project started from
  and it remains a first-class one.

**Roles.** Named overlays on `DEFAULT_PRIVILEGES` (`core/auth.py:28-44`, 11 keys, AST-verified),
resolving built-in default → role → user. `is_admin` stays as the superuser role rather than
being replaced, because 107 call sites depend on it and rewriting them at once is how this goes
wrong. This is `Law 14` applied to authorization: the dict is already a control plane, just
under-populated.

**The clean-up half, which is the part with no other home.** "Extensive RBAC cleaning" is four
concrete preconditions, all measured:

1. **Close the fail-open default.** `privs.get(key, True)` at `src/auth_helpers.py:216` grants on
   a typo. `P11-01`. **Done 2026-09-18** — `resolve_privilege` in `src/auth_helpers.py` is now the
   one place that answers "what does this privilege resolve to": stored value, else the registry's
   declared value, else denied. *(Line was `:172` here and in `P11-01` until 2026-09-18; the guard
   has been at `:216` and the registry at `core/auth.py:28-44` — `Law 6`, a number copied between
   documents instead of re-measured.)*
2. **Audit all 107 `require_admin` sites** against the role model — 87 direct calls plus 20
   `Depends(require_admin)`, non-test Python. `P11-02b`. **Done 2026-09-18** —
   `.pantheon/P11-AUTH-MAP.md` holds the table and `.pantheon/check-auth-map.py` fails when it
   drifts from the tree. *(The number was 103 here and in the row until 2026-09-18, and 84 before
   that. Both were greps: `webhook_routes.py` imports the gate under an alias, so five of its
   calls were invisible while six differently-named calls in `shell_routes.py` were counted —
   wrong in both directions at once. The population is derived by AST now, which is why this is
   the last time it moves for that reason.)* **And `require_admin` is one of four admin gates**:
   22 inline decisions in `auth_routes.py`, a reimplementation at `shell_routes.py:54` with six
   callers, and `owner_is_admin_or_single_user` at eight more — 36 sites no `require_admin` sweep
   can see, and the reimplementation does not behave the same with auth disabled. `B543`.
3. **Resolve the `_ADMIN_TOOLS` collision.** `P11-02c`. **Done 2026-09-18** — the execution gate
   is `tool_execution._ADMIN_ONLY_TOOLS` (11 names, blocks non-admins) and the prompt/schema
   force-include is `agent_loop._ADMIN_PROMPT_FORCE_INCLUDE` (15 names, grants nothing). Nothing
   binds `_ADMIN_TOOLS` any more, so the name in this entry is history.
4. **Reconcile the fifteen route files with no auth call of their own** — nine of which do in
   fact make one; six are the real unknowns. `P11-02d`.

**What this does not decide.** Where an operator administers any of it. That gap is real and is
now `P11-11`: the answer is to extend the admin panel that already ships, not to invent a second
one.

---

## D-2026-08-26-08 · The Brain keeps its edges and loses its picture

*Written 2026-08-28 for the same reason as the entry above: this is one of the five corrections
the roadmap names as having overturned an earlier plan, and `Brain`, `graph`, `confetti` and
`force-directed` all returned zero hits in this file. It lived only in a phase preamble 1,200
lines into the tracker, which is the shape a fresh agent reads as an omission rather than a call.*

**Decided:** no canvas, no force layout, no starburst, no confetti. The data model survives whole.

**The owner's words:** *"We dont need the visual 'confetti' of memories. Just as long as memories
and persistence/long term knowledge of projects etc has permanence."*

**Why.** The force-directed constellation is the part of a competitor's version that looked most
impressive and was the reason it went unused. A beta screenshot of that product showed 616
entries and 614 connections — about one edge per node, rendering as one hub with a starburst of
spokes and a periphery of dots joined to nothing. A graph at that ratio promises a structure the
data does not have.

**What survives, and it is most of it.** Typed edges — `supersedes`, `contradicts`,
`derived_from`, `co_occurs` — are kept as **data**, because each one changes what retrieval
returns whether or not anyone ever looks at it. A superseded memory stops surfacing; a recorded
contradiction surfaces both sides with the conflict named. The test for an edge is whether a
query is better for it, not whether it draws well: an edge that exists only to be drawn is not
worth storing.

**What the Brain surface becomes.** Something a person can read, search, filter, sort, inspect
and correct. Not something they navigate by dragging.

**What would reopen this:** nothing about rendering. If someone later wants a visualisation, it
is additive and it argues for itself on its own merits — it does not get to shape the data model
on the way in.

---

## D-2026-08-27-01 · `CREDITS.md` is the credits file; `ACKNOWLEDGMENTS.md` merges into it

**Decided:** `CREDITS.md` is authoritative. `ACKNOWLEDGMENTS.md` is merged into it in full and
then deleted. `NOTICE` keeps pointing at `CREDITS.md`, which it already does. `P0-19`.

**The problem it settles.** Both files exist, both claim to be the credits file, and they
disagree. `ACKNOWLEDGMENTS.md` is upstream's — 9,409 bytes, dated with the fork, and it still
opens *"Odysseus stands on the shoulders of a lot of open-source work."* `CREDITS.md` is
Pantheon's — 3,782 bytes, written on 2026-08-26, and it leads with Odysseus as it should. The
detail lives in the upstream file; the correct framing lives in ours. Neither is currently
complete, which is why `P0-20` … `P0-26` all stall behind this call.

**Why `CREDITS.md` wins.** Three reasons, in order of weight:

1. **`ACKNOWLEDGMENTS.md` speaks in upstream's voice about upstream's project.** That is the
   same defect as the root `ROADMAP.md` in `P0-28` — inherited prose flying this project's
   name. A credits file that opens by describing a different project is wrong regardless of how
   good its contents are.
2. **`NOTICE` already names `CREDITS.md`**, and `NOTICE` is the AGPL §5(a) artefact. Moving the
   licence-bearing pointer is riskier than moving the prose it points at.
3. **`Law 7`.** Two files claiming the same fact is exactly the condition that law exists to
   end, and it has already cost us: `P0-14` could not be re-ticked because there was no
   agreed place to put the second upstream identity.

**Nothing is subtracted.** Every credited party, every licence note and every adapted-code
attribution in `ACKNOWLEDGMENTS.md` moves into `CREDITS.md` first, and the merge is verified
party-by-party before the file goes. This is consolidation, not removal — `Law 1` still
applies, so the deletion is marked on the task line and named in the commit.

**What it unblocks.** `P0-20`, `P0-24`, `P0-25` and `P0-26` all write into "the credits file"
and now know which one. `P0-14` can be re-ticked once the second upstream identity —
`odysseus-dev/odysseus`, which the code and docs referenced 47 times before the sweep — is
named in both `NOTICE` and `CREDITS.md`. Until it is, the AGPL §5(a) attribution names one of
two upstreams, and this repo cannot go public.

---

## D-2026-08-26-01 · P2-01 — delete `is_safe_file_type` entirely

**Decided:** delete the function and its call site whole. Both blocklists go: the
9 blocked MIME types *and* the 9 blocked extensions
(`.exe .dll .bat .cmd .vbs .ps1 .jsp .asp .aspx`).

**Why this is defensible and not just permissive.** The scouts verified all four
load-bearing facts against the source:

- **Nothing on the server executes an upload.** No exec path touches `UPLOAD_DIR`,
  and `UPLOAD_DIR` is not a static mount — `app.py:509` mounts only `/static`.
- Every download that names a file carries `Content-Disposition: attachment`.
- `X-Content-Type-Options: nosniff` is set, and the app CSP applies.
- `.svg` — the one genuine stored-XSS vector in this area — was **never** in either
  blocklist, so the check was not buying what it appeared to buy.

**What this costs, stated plainly.** Two things the check really did do, and now
does not:

1. The extension blocklist is libmagic-independent, so it caught `.exe` on every
   install regardless of whether python-magic was present. That goes away.
2. The `?thumb=1` branch (`routes/upload_routes.py:402`) passes no `filename=`, so it
   emits **no** `Content-Disposition` at all. "Every download carries attachment" is
   true of the named-file path, not that one.

Accepted deliberately. This is a single-admin box on a home LAN with no other users,
where the operator uploading a `.exe` is the operator who owns the machine.

**What would reopen this.** A second user account. Any route that serves an upload
without forcing disposition. Any exec path that reaches `UPLOAD_DIR`. If Pantheon
ever grows a multi-user or hosted mode, this decision is void and the check comes
back — stronger than upstream's, with `.svg` in it.

**Not in scope.** `P2-24`'s font-upload allowlist stays and gets stronger: those
files land under the static mount and are served with no forced disposition. That is
the genuine exception, and it is not affected by this decision.

---

## D-2026-08-26-02 · R-06 — stay private, close the licence gaps, flip public when ready

**Decided:** the repo stays private. `P0-14 … P0-27` — the notices, the credits and
the AGPL §13 source link — close first. Public comes after, on our timing.

**What that means for the build loop.** Agents cannot clone the fork, so until the
flip:

```
agents → read /work/base (upstream at b4d1293) → produce patches
       → cybertooth applies → commit → push
```

The desktop bridge stays on the critical path for writes. It has dropped three
times, so every batch of agent work lands as a reviewable patch rather than a live
edit, and nothing is left half-applied when the link goes.

**Why this is the right order anyway.** The §13 source link is not paperwork — it is
the one obligation that attaches the moment other people can reach the software.
Publishing first and fixing after would mean shipping the fork in exactly the state
the audit was written to prevent.

**What would reopen this.** Nothing in the plan. The flip is a P0 completion event,
not a decision to revisit.

---

## D-2026-08-26-03 · The themes stay, and so do the animated backgrounds

**Decided:** Odysseus's theme system is kept intact — all 16 built-in themes, the 8 custom
slots, and the per-theme animated backgrounds. This is a **keep**, and it constrains
everything downstream that touches colour.

**What is protected, precisely.**

- The 16 entries in `THEMES` (`static/js/theme.js:11`) and their `bg / fg / panel / border
  / red` values. Tune a value if it is genuinely wrong; do not restyle a theme wholesale
  and do not remove one.
- `THEME_DEFAULT_PATTERN` — the map that gives each theme its own background. This is the
  feature that makes the themes feel authored rather than recoloured: `midnight` gets
  rain, `cyberpunk` gets synapse, `forest` gets petals, `ocean` gets constellations,
  `terminal` gets perlin-flow, `retrowave` gets embers, `cute` gets sparkles.
- The 8 patterns and their machinery: `_BG_CLASSES`, `_CANVAS_PATTERNS`, the seven
  `createElement('canvas')` animators, the `bg-pattern-*` classes and the `*-canvas`
  element ids. `dots` is the CSS-only one (`style.css:209`); the other seven are canvas.
- The per-theme controls layered on top: `--bg-effect-color`, `--bg-effect-intensity`,
  `--bg-effect-size`, and the frosted toggle.

**What this cost — and it was worth finding.** `P1-01`, the headline task of the entire
token phase, was written as *"define `--accent` in `:root`"*. Auditing it against this
decision showed it would have destroyed the thing being protected:

Of the 799 `var(--accent…)` sites in `style.css`, **521 are `var(--accent, var(--red))`**.
They resolve today to the theme's own `red`, which `applyColors()` sets at
`static/js/theme.js:263`. A `:root` definition beats a fallback — so all 521 would have
flipped to one global colour, and all 16 themes would have converged on it in one commit.
The task would have reported success. Every screenshot would have looked deliberate.

`P1-01` now sets `--accent` **per theme**, seeded from that theme's `red`, beside the
existing `--red` line in `applyColors()`. The 521 fallback sites resolve to exactly what
they resolve to now, the bare sites resolve for the first time, and each theme keeps its
identity. Strictly better than the original plan, and it costs less.

> **Corrected 2026-08-27, and the correction is its own lesson.** This entry said **508**
> and named a function called **`applyTheme()`**. The real count is **521** — four
> independent methods agree, and `static/style.css` has one commit in this repo, so the
> figure was wrong when written rather than gone stale. There is no `applyTheme()` in
> `theme.js`; the function is `applyColors()` at `:257`, and the only `applyTheme` in the
> tree is a dead call at `slashCommands.js:876` guarded by an `||` that can never be
> satisfied. **A third correction matters more than either:** `--red` is set at **three**
> sites, not one — `theme.js:263`, the first-paint inline script at `index.html:29`, and
> `login.html:54`. One line in `applyColors()` alone leaves a flash on every cold load and
> leaves the login page without `--accent` permanently. All three get the line.
>
> The 508 had been copied into three documents, including this one and `FORBIDDEN.md`.
> That is `Law 6`'s exact failure mode occurring inside the documents that define it.

> **LANDED 2026-08-30, and the count moved a fourth time.** 508 → 521 → 535 → and at
> implementation **816 sites, 553 of them `var(--accent, var(--red))`**. Every figure above
> is kept because the sequence *is* the argument for `Law 6`; none of them was right for
> longer than a few days, and `static/style.css` turned out to have three commits in this
> repo rather than the one this entry claimed.
>
> **What the numbers hid, and no version of this entry saw:** the population is not two
> classes but three. 562 sites resolve to the theme's red and do not move; 204 paint for
> the first time; and **63 carry a hand-picked fallback that is not red, so defining the
> token changes their colour.** Twelve of those were never accent sites at all — a green
> *verified* badge, two link blues, an amber supervisor rung — reaching for
> `var(--accent, <the real colour>)` because `--accent` did not exist and the fallback was
> the actual intent. Left alone, `.skill-verified` would have rendered in the same hue as
> `.skill-needsmark` on all sixteen themes. They now name the semantic token they meant.
> The remaining fifty are hover borders, focus rings and drag ghosts, which is what
> `var(--accent, …)` asks for and what this row exists to deliver.

**Still allowed.** `P10-04` (contrast audit across all 16 themes) and `P10-05`
(reduced-motion guard over the 7 animators) both stand. A reduced-motion guard **respects
an operating-system setting** — it does not disable the feature, and an agent that reads
it that way has misread it. New themes may be added; new patterns may be added.

**And the owner named two directions, unprompted, twice — they belong in the decision that
governs what this system may grow into rather than only in a task row.** First, more themes,
including unique ones. Second: *"possibly even ASCII art subtle in the background for the entire
platform depending on the theme selected."* That second one is specified as `P9-16` and is
additive by construction — one entry in `_BG_CLASSES`, one in `_CANVAS_PATTERNS`, one init
function beside the seven that already exist. Neither direction touches an existing theme, which
is why both are allowed under a decision whose whole purpose is that the existing ones survive.

**What would reopen this.** Nothing. This is a product decision, not a technical one.

---

## D-2026-08-26-04 · The deployment assumption changed — what that voids

**What changed.** Pantheon was planned for one self-created admin on a home LAN with
disposable data. It is now being planned to survive **real infrastructure**: OIDC/SSO against
a bring-your-own provider, roles, and admin-controlled throttling and quotas. `P11` and `P12`
exist because of this.

**This is not a rewrite of the earlier decisions. It is their trigger condition arriving.**
Each of the following was decided honestly for a single-admin box, and each named the
condition that would void it. The conditions are now foreseeable rather than hypothetical.

| Decision | What it assumed | What now |
|---|---|---|
| **D-2026-08-26-01** — delete the upload type blocklist | "a second user account" listed as a voiding condition | Stands for today's deployment. `P11-09` restores it — **with `.svg` in it this time** — gated on multi-user being enabled, not unconditionally. |
| **P2-10** — delete the upload concurrency guard | one operator cannot meaningfully denial-of-service themselves | Reasoning collapses under real users. Becomes `P12-06`: an admin-controlled per-role setting, default off. |
| **P2-05** — drop the memory-import allowlist | nothing is persisted or re-served, so extension filtering guards nothing | Still true, and still the right call. But the **size and rate** limits become the real control, which means they must be per-role and adjustable — `P12-01`, `P12-05`. |
| **P2-08** — scale the attachment budget off the context window | one operator, one machine, one window | Right shape, wrong ceiling. Under `P12-04` it gets a per-role cap, which is also what stops a proven-window scale-up from handing someone twelve untrusted skill blocks. |
| **P2-21** — admin-gate the built-in capability reads | argued as cheap insurance on a single-admin box | No longer insurance. `P11-10` makes it required. |

**The one that does not move.** `P2-25` and `P2-26` — do not prune the tool blocklists — get
*stronger* under multi-user, not weaker. Every argument for keeping them assumed a trusted
operator; none of them assumed an untrusted one.

**What this decision explicitly does not do.** It does not turn Pantheon into a SaaS product,
add a subscription surface, or introduce a hosted tier. It makes a self-hosted platform
survivable at organisational scale, which is a different thing — and it is what makes "use it
internally at your company" from the README an honest offer rather than a slogan.

**Sequencing.** `P11` and `P12` depend on nothing in `P0`–`P10` and block nothing in them.
They are a parallel track. The one real ordering constraint inside it: **`D-05` telemetry comes
before anything adaptive**, because you cannot tune a limit you cannot measure, and today token
usage is stored as a running counter with the time dimension discarded at write.

---

## D-2026-08-26-05 · Cookbook becomes the Forge

**Decided:** `Cookbook` → `Forge`. `P0-29`.

**Why the old name failed.** It reads as a recipe box. It is a model-serving control plane:
remote host registry with SSH keys and connection testing, GPU detection and hardware fit,
weight downloads from HuggingFace and Ollama, vLLM / llama.cpp / Ollama launches held open in
tmux, process kill, task-status polling. Seventeen routes. Raw weights and hardware go in; a
running inference service comes out.

**Why not Olympus** — and this is worth recording, because it is a positioning decision rather
than a naming one. Olympus would have cast the models as gods in residence. AI is already
under heavy and often fair criticism for exactly that framing, and a self-hosted tool has no
business adding to it. The name would have made a claim about what these things *are*. Forge
makes a claim about what the operator *does*, which is the honest one and the better story.

**`recipe` survives.** 242 occurrences, and a vLLM recipe genuinely is a parameterised launch
config — the confusion was never about recipes, it was the section name. Renaming it would be
churn for its own sake.

**Scale.** **3,529** occurrences, **171** files, 43 paths (re-measured 2026-08-27; the old 3,533 / 172 counted this tracker's own text) — larger than the Odysseus→Pantheon sweep
was at 2,929. `scripts/pantheon-init.sh` is proven and parameterises cleanly, and it now
carries four fixes learned the hard way. Use it; do not hand-roll a second sweep.

---

## D-2026-08-26-06 · The decision ledger, answered — all eighteen

**All eighteen open calls are settled.** Recommendations taken, hybridised with the scaling
track that opened after the ledger was written. Five answers shifted because the deployment
assumption changed mid-conversation; those are marked **amended** and the reason is on each.

The ledger itself is superseded by this entry.

### Finishing P2

| | Answer | Note |
|---|---|---|
| **P2-05** | **Drop the allowlist entirely.** Decode; reject only what fails. Keep the PDF extractor and the `.json` fast path as branches. | Nothing is persisted or re-served, so extension filtering guards nothing. **Amended:** size and rate become the real control, which makes them `P12-01` / `P12-05` per-role settings rather than constants. |
| **P2-08** | **Scale the budget off the model's context window**, falling back to today's 24,000 when the window cannot be proven. Keep first-come-first-served. | **Amended:** gets a per-role ceiling under `P12-04`. Must use `budget_context_for_model(…, fallback=0)` — the same function `P2-09` got wrong. Reconcile all three numbers together: shared 24,000, PDF 15,000, per-file 30,000. |
| **P2-10** | **AMENDED — do not delete it. Make it an admin control, default off.** | The original recommendation was delete, reasoned on "one operator cannot denial-of-service themselves". That reasoning does not survive `P11`. Lands as `P12-06`. |
| **P2-12** | **Drop the size clause in both files, and pin `_has_visible_attachments` to the old predicate.** Keep the two filename patterns. | Fixes the visible bug and changes nothing else. The related-thread lookup is out of scope and stays out. Write the first test — there is no coverage anywhere. |
| **P2-14** | **Anchor patterns 1–6 to a whole-message match; convert pattern 7 into a confirmation mode** that arms the approval gate instead of stripping tools. | "Ask me before using tools" currently costs 81 tools plus all MCP. That is not an over-eager filter, it is an inverted one. `blocks()` and `block_all_tool_calls` stay intact. |
| **P2-18** | **Fix the precedence bug generally, delete the three consumerless flags, flip `deep_research` on.** Flags stay UI hints. | No server-side enforcement: `/api/auth/features` is auth-exempt, so flag state is world-readable and never was a boundary. Leave `sensitive_filter` and the `can_use_research` privilege alone. |
| **P2-20 + P2-23** | **Build only what is genuinely dead — RAG and feature toggles — and resurface the user-facing RAG module**, not the admin one. Wire both into `inits` and `refreshAll`. | MCP and tokens already have live UIs in settings; rebuilding them in the admin panel is `Law 14` in miniature. Three ids and a wiring fix turn a module that already runs every boot into a working feature. |
| **P2-21** | **Gate the two GETs, write the missing list loader, then flip the flag.** | **Amended from "cheap insurance" to required** — `P11-10`. Any logged-in non-admin can currently read all 60 built-in tool instruction blocks. |
| **P2-22** | **Target `/api/image/upscale-local`** — local Real-ESRGAN. Add the `controls.js` section and the `toolbar.js` entry. | Self-hosted is the premise; a feature that silently needs a second server is not shipped. A backend selector is the right destination once a GPU host exists — file it then, defaulting to local. |
| **P2-25 · P2-26** | **Prune nothing.** Correct the must-stay documentation and close both. | The measured prunable set was effectively empty, and both lists match with `startswith`, so removing one pair silently unprotects its children. **These get stronger under `P11`, not weaker** — every argument for them assumed a trusted operator. |

### Re-landing run 01

| | Answer | Note |
|---|---|---|
| **P2-09** | **A checkbox — "scale to the model's context window"** — that disables the number field when ticked. The number becomes the ceiling. | A magic `-1` in a field labelled "Max" is something you rediscover by reading source. Re-land via `budget_context_for_model(url, model, fallback=0)` at `agent_loop.py:4342`. The ceiling matters: skills arrive as untrusted context. |
| **P2-13** | **Thread an `explicit_params` set from the payload builder.** The clamp becomes a setdefault for everything else. | Dropping both clamps was the purer un-nerf and is not crazy, but that model family genuinely degenerates above 0.2. The explicitness signal is worth having for every future "default, not cap" question. **Keep the Anthropic ceiling** — that API 400s above 1.0. |

### Before the repo goes public

| | Answer | Note |
|---|---|---|
| **P0-18** | **`AGPL-3.0-or-later`**, with real SPDX headers. | Matches upstream. Narrowing below the parent creates a compatibility puzzle for anyone combining the two, in exchange for control over a future revision there is no reason to fear. |
| **P0-14 prereq** | **Name both, and say which is which** — forked from the clone source, upstream project referenced as the other. | Unless the operator knows one is a mirror or a rename, in which case say so and this becomes simpler. The git remote is verifiable evidence; so are the 47 in-code references. An attribution that reports both cannot be wrong. |
| **P0-23** | **Delete the file and its credits row.** | 1,468 bytes, three glyphs, metadata reading `Untitled1 / Copyright (c) 2025, Unknown`. The only licensing item that is affirmatively false rather than merely incomplete. Nothing uses three glyphs. |
| **P0-28** | **Delete the root `ROADMAP.md`.** Point everything at `.pantheon/ROADMAP.md`. | Two files with the same name saying different things is `Law 7`'s exact failure mode — it is how `FRONTIER-NOTES.md` ended up still calling the project Odysseus. A public "help wanted" page is a real thing to want and `CONTRIBUTING.md` already is it. |
| **P0-13** | **Its own session.** Three or four directions, pick one, then favicon, tray icon and the nine inline SVG copies follow. | The identity is what people see before reading a line of the README, it is cheapest to get right while nothing depends on it, and it is a different kind of work from everything else here. A placeholder reliably becomes permanent. |

### The two couplings

| | Answer | Note |
|---|---|---|
| **B02** | **Drop the extension gate entirely.** The backend sniff becomes the single decision point. | Two lists that must agree is the bug we keep having. Worst case the button opens something that turns out not to be text, and the backend says so. |
| **B03** | **One toast naming what was rejected and why.** | Silent data loss is the worst failure mode — the person believes something happened that did not. Keeping rejected files in the composer is nicer and is a follow-up, not a blocker. |

**What did not change under the scaling track.** `P2-01`'s deletion stands for today's deployment
and is restored under `P11-09`, with `.svg` in it — the condition it named has arrived, not
passed. `P2-25` and `P2-26` get stronger. Everything else is as recommended.


---

## D-2026-08-29-01 · One severity ordering, in Python, and what "unknown" means

`P7-06` needed an answer to a question the 13-value `ToolEffect` taxonomy does not contain:
**which of two effects should a person worry about more.** Three decisions came out of it and all
three are the kind someone re-derives differently in six months, so they are written down.

**The ordering lives in Python and nowhere else.** `_EFFECT_SEVERITY` and `_EFFECT_PHRASE` sit in
`src/tool_capabilities.py`, beside the enum they rank, and the wire carries the resolved rank and
the resolved words. No JavaScript copy of either exists and two tests enforce that. The reason is
not tidiness: a second home for an ordering drifts the first time a value is added to the enum,
and the failure mode is that the same action reads as harmless on one surface and severe on
another — which is not a cosmetic disagreement when the surface is a consent card. The cost is
that a purely presentational choice now requires a backend change; that is accepted.

**The ordering itself, lowest to highest:** `ui_side_effect · user_interaction · read_public ·
read_workspace · brokered_network_read · write_workspace · read_private · execute_code ·
network_egress · write_private · external_side_effect · admin_change · destructive`. The two
arguable placements: **`read_private` above `write_workspace`**, because a scoped workspace write
is reversible and reading private data is an exfiltration precursor; and **`admin_change` above
`external_side_effect`**, because changing settings for everyone outlives the run. Ranks are
spaced by ten so a value can be inserted later without renumbering; only the order is meaningful.

**Unknown fails high.** An effect value nobody has classified ranks *above* `destructive`, not
below `ui_side_effect`, and bands to `serious`. This is the same rule the module already applied
to unknown tools, and it is the only safe direction: the alternative is that a new enum member
renders as "no consequence" on a surface that has not been updated. A mutation that inverted this
survived the entire suite until `tests/test_tool_capabilities_effects.py` was written for it.

**What the seal actually protects, corrected here because three files got it wrong.**
`_canonical_digest` hashes `_binding_payload`, a server-side dict that includes the alphabetically
sorted `effects` tuple. `public_payload()` is a *derived view*, built fresh on each call and never
read back as authority. Three comments claimed the public payload's shape fed the digest and that
the sealed record therefore "cannot carry more"; that premise sent the presentation threading
through every event and every consumer, and refutation found three card producers shipping
unranked as a result. The presentation now lives inside `public_payload()`, all five producers get
it from one place, and `action.effects` stays alphabetical because *that* list is the sealed one.
**`FORBIDDEN.md` Part 2 still stands unchanged** — the seal, the TTL, the single-use consumption
and the owner binding are untouched. What was lifted was a misreading of it.

---

## D-2026-08-29-02 · The trust ladder — three rungs, and what a "yes" is worth

`P7-03` and `P7-04` built the ladder. Six decisions came out of them that someone will
re-derive differently in six months, and two of the six were only settled because refutation
proved the first answer inverted the control it was meant to strengthen.

**Three rungs, not the design's five.** `TrustRung` is `ask_every_time · allow_listed ·
gate_on_untrusted`, the last being the default and today's behaviour. `.pantheon/design/pantheon-v10.html:1721`
draws five, and two of them are not gate settings. **"Plan only"** is a mode you enter — a tool
allowlist plus a directive — so putting it in an enum `decision_for` switches on would claim a
control this code does not have. **"Auto-pilot"** is what `gate_on_untrusted` feels like in a
clean chat, and the design's own note says so: *"auto-pilot isn't a new top rung. It's already
the default. The ladder is added below current behaviour, not above it."* That is `P7-05`,
superseded and re-filed as an acceptance criterion; it is discharged in the ladder's copy, where
the default leads and is badged *"What you have now"*.

**A blanket approval does not outrank a rung that asks.** This is the one that inverted.
`approval_gate_bypassed` short-circuited `decision_for` before the rung, and both allow buttons
set `allow_remaining_actions` — so on `ask_every_time`, approving one harmless action in a clean
run disarmed the gate, and a later round fetched a hostile page and ran an exfiltration command
**with no prompt**, an action the *default* rung stops. The two stricter rungs were strictly less
protected than the one below them. The reason it happened is worth keeping: before this row a
card could only exist once taint had armed the gate, so a bypass was always granted under the
same threat model it then relaxed. A rung mints cards in clean runs, and **a yes given when
nothing was wrong must not spend itself after something is**. The approved action still runs —
it is authorised by the sealed exact grant, bound to that owner, session, tool and content.

**A standing allow-rule does not survive taint**, for the same reason in a different costume. A
rule is a standing yes to a *routine* action; a run carrying someone else's text is not routine.
Without this, a *"anything starting with git"* rule let `git push --force` run unprompted in a
tainted run that the default rung stops.

**No regular expressions in the allow-list, ever.** A regex here is two problems: users cannot
write them correctly, and a catastrophic-backtracking pattern is a denial of service on a live
tool-dispatch path. Three explicit kinds — `any`, `exact`, `prefix` — normalised with `strip()`
and nothing more, because matching *less* is the safe failure direction for a control that only
ever grants. A person picks a scope on the approval card; nobody authors a pattern. A `git s`
prefix rule *does* match `git shove-everything`, and that is pinned rather than papered over: a
token-boundary rule would equally block `git status`, separating nothing while making the control
impossible to predict from its own name — and a control that is hard to aim gets aimed wide.

**`coerce_trust_rung` fails to the *default*, not the strictest rung** — the opposite of
`effect_severity`'s fail-high rule, and deliberately. An unknown *effect* is something we might be
under-warning about; an unknown *rung* is a corrupt setting, and answering it by switching a
working install to confirm-everything reads as the product breaking. **But that only holds if a
bad value cannot be stored**, and it could: `ask_every_tim` returned `200`, echoed the typo back,
and left the install on the default, while `manage_settings` answered *"Set trust_rung = ask every
time."* Both write paths now reject an unknown rung at the door. `trust_rung` deliberately has
**no env layer**, because `set_settings` materialises every key on the first admin save and the
instance setting outranks the env var from then on — an operator's hardening silently undone by
someone opening Settings. `B20` carries that defect where it already exists.

**Rules are owner-scoped and revocable, and the revoke screen shipped with them.** The store's
five-second snapshot TTL is defended on the grounds that a revocation lands before the user
finishes reading the confirmation — which was an empty argument while nothing in the product could
revoke anything. A grant nobody can see is one nobody thinks to take back, and the widest grant
here is one click on an approval card.

---

## D-2026-08-31-01 · Telemetry is allowed. Phoning home is not. The test is the address.

`Law 16` landed in the morning as *self-hosted by default*. The owner amended it the same day,
and the amendment is worth its own entry because it converts a restriction into a specification:

> *"telemetry is fine, but 'phone home' to an external destination is not allowed. if the user
> wants to establish their own telemetry endpoint, they can bypass this law and do so… like
> Prometheus or Grafana etc.. maybe even enrolling other services to connect like OpenSEO, or
> other CRM products"*

**The rule is about the destination, not the activity.** Measuring is not the sin; sending what
you measured somewhere the user did not choose is. Every question of the form *"is X allowed?"*
is rewritten as ***"who owns the address at the other end?"***

**Why this needed writing down.** The obvious misreading — *no telemetry, we are privacy-first* —
is the one an agent reaches for, and it is wrong in both directions. It would ban the operator's
own Grafana, which the owner explicitly wants, and it would leave someone running Pantheon on
their own hardware with no way to see what it is doing. That is `Law 15` failing in a different
costume: the capability exists, nobody can reach it. Meanwhile the same misreading would *permit*
"anonymous aggregated usage stats" to a vendor, because it sounds harmless and is not the word
"telemetry". The address test gets both right and needs no judgement call.

**What follows from it, concretely:**

1. **Collect freely, locally.** `P14`'s events table is not a `Law 16` problem and never was.
   Storing measurements on the machine that produced them is not egress.
2. **Export only to a configured address, with no default.** An empty destination is not a
   disabled feature — it is the *only* correct shipped state. A default endpoint here would be
   the whole defect, whatever its value.
3. **There is no consent ceremony that makes vendor telemetry acceptable.** Not opt-in, not a
   dialog, not "anonymised". This is deliberately stricter than the industry norm, and it is the
   owner's call to be stricter.
4. **The same shape covers integrations generally** — Prometheus, Grafana, OTLP, a CRM webhook,
   OpenSEO. They are not special cases needing new policy; they are instances of *the user owns
   the far end*, which is what the existing Integrations system already models.

**Cost, stated honestly.** Nobody upstream will ever know how Pantheon is used, so there is no
crash-rate signal, no adoption data, and no way to learn that a feature is broken for everyone
except by being told. That is a real price and it is paid on purpose: this is a product people
run on their own machines, and the one thing they are buying is that it does not report on them.

**Filed as:** `P16-12` (the export), `P16-13` (the guard that keeps it honest). `P14` is unchanged
by this — it was always local.

---

## D-2026-09-01-01 · Who this is for, and what that settles

The owner, closing the telemetry question and setting the product's shape in the same breath:

> *"I don't plan to openly host Pantheon. This is legitimately for my own private stack and
> whoever else wants to make it their private stack as well. Even companies. […] the thing I lose
> is negligible because I'll be using my own product here. Extensively.. Fully. Therefore - I will
> likely find the bugs. And it being open source, people can create issues on GitHub."*

And the north star, from the same message:

> *"I'd love for this platform to be able to automate anything I don't want to do on the
> computer/internet or on my network (even my parallel networks etc)"*

**The telemetry question is closed, and closed on evidence rather than principle.** The argument
for a vendor pipe was that bug reports do not happen. Here the primary user is the maintainer,
using it fully, daily. He is the sensor, and he is a better one than any crash-rate curve —
he sees the bug *and* knows what he was doing when it happened, which is the half telemetry
never captures. GitHub issues carry the rest. `D-2026-08-31-01` stands; this is why it costs
nothing.

**What that re-ranks, and it inverts the order I had:**

* **`P16-15` (local self-checks) goes first.** If the maintainer is the instrument, give the
  instrument a dial. `H01` is the proof: a year of staged, invisible email that a local count in
  front of a person would have surfaced in a week. This is now the highest-value row in `P16`.
* **`P16-14` (diagnostic bundle) is about *other people's* issues, not ours.** Open source means
  strangers file bugs; a bundle is what makes those reports usable rather than *"it broke"*.
* **`P16-12` (Prometheus/OTLP) is an operator feature, not a bug-signal.** Still wanted — for the
  person running it, on their own Grafana — but it is no longer the answer to anything.

**"Not openly hosted" is a default, not a guarantee, and the security posture does not relax.**
*"Whoever else wants to make it their private stack, even companies"* means multi-user, roles and
an auth boundary all still matter (`P11`), and it means somebody will eventually put this on a
public address whatever the intent. Every control in `FORBIDDEN.md` Part 2 stays. The correct
reading of "private stack" is *this is not a SaaS and has no tenant model*, not *the boundary can
be weaker*.

**"Even my parallel networks" is a capability requirement and is not currently met.**
`model_discovery` scans loopback, `host.docker.internal`, the local LAN and Tailscale peers —
one network at a time, implicitly. Reaching several segments deliberately is a different feature.
Filed as `P16-16` rather than assumed.

**And the north star is worth writing down because it settles arguments about scope:** the target
is *automate anything the owner does not want to do on his machines, his internet, or his
networks*. That is why the tool surface is wide, why `P8`'s Workshop matters, and why `Law 16`
is about **defaults** rather than capability — a product meant to automate everything cannot be
one that refuses to reach anything. It reaches what it is pointed at, and nothing else.

---

## D-2026-09-01-02 — the events table keeps shape, not content, and the window is finite

`P14-01`. Two decisions were needed to build the append-only events table, and both cut against
an instinct this project otherwise holds.

**1. `session_id` is a plain column, not a cascading foreign key.**

The tidy choice is `ForeignKey("sessions.id", ondelete="CASCADE")`, and it would delete the cost
of a conversation along with the conversation. That defeats the point: *"what did last month
cost"* has to survive tidying up, and sessions are archived and deleted routinely — that is what
`cleanup_service.py` is for.

This is in tension with **"data is disposable"**, so the reasoning has to be explicit rather than
convenient. What makes it defensible is what the table holds: timestamp, session id, owner, model,
endpoint **label**, token counts, outcome. **No message text, no prompts, no responses, no
thinking.** Deleting a session removes the conversation; keeping its rows here leaks none of what
the deletion was for. What survives is the *shape* of the usage, which is the only thing the phase
was ever about.

There is a test that fails if a foreign key is ever added, and one that greps every column of a
recorded row for planted secrets.

**2. Retention ships finite — 90 days — and `0` means keep everything.**

An append-only table with no ceiling is a defect on somebody's home server, not a feature. Ninety
days answers every question this phase asks (*what did last month cost*, *did that change help*)
without the table becoming the largest thing in the database. Keeping everything stays available
and is a choice someone makes, rather than one they inherit from nobody having thought about it.

Pruning is time-gated in-process, following `rate_limiter.py`'s pattern, because this product has
no daily job runner and adding one to run a `DELETE` would be the larger change.

**`events_retention_days` is settings-only, and the absence of an env var is the decision.**
`get_setting` merges `DEFAULT_SETTINGS` on every read, so an env fallback beneath a **truthy**
default can never execute. That shape was found dead twice (`H06`, `B20`) and turned on exactly
this distinction in `P16-05`. It was registered in `.env.example` and all three compose files here
before the same check caught it a fourth time — and then removed rather than left as decoration,
because a knob that cannot move is worse than no knob. Retention is not a boot-time concern.

**What this does not decide.** `duration_ms` exists and is NULL: round latency is not available at
`accumulate_token_usage`, and threading it through is `P14-02`. The column ships now so that row
needs no migration. Saying so on the row is cheaper than a column added later by a migration
nobody wants to write.

---

## D-2026-09-01-03 — this is an orchestration harness; LAN-to-LAN is not a threat model

The owner, on `P16-16` and the `P16-20` I filed beside it:

> *"internal comms, LAN to LAN etc is totally fine. we arent building fort knox. just an
> orchestration harness etc.."*

**That corrects an emphasis I was drifting into, and it is worth stating precisely rather than
just softening the language.** `P16-16` shipped network scoping and I wrote it up as a *boundary* —
"enforced, not advisory", "refused before DNS" — and then filed `P16-20` to close the remaining
hole with a network namespace or an nftables rule set. All of that is coherent engineering for a
product whose threat model includes *the agent, or something wearing it, trying to get out*.

That is not this product's threat model, and pretending otherwise costs real things.

**What the scoping is actually for: directing the agent, not defending against it.** An operator
who says *"work on the lab"* wants the lab's machines discovered, the lab's endpoints offered, and
the agent's attention on the lab — not a jail. The failure it prevents is a **mistake**: a model
list that mixes the lab GPU with the production GPU, a sweep that wanders into the printer VLAN, an
agent that helpfully "fixes" the wrong box. Those are orchestration failures, and scoping fixes
them completely.

**What it is not for: containing a hostile or compromised run.** If something is executing arbitrary
shell on the operator's machine, it is already inside the network. Chasing that with per-run egress
jails buys a guarantee nobody asked for, in exchange for a large amount of platform-specific
plumbing — netns on Linux, pf on macOS, something else on Windows, all of it able to break a working
install in ways that look like the product is broken rather than the sandbox.

**Consequences, so this does not get re-derived:**

* **`P16-20` is reframed and deprioritised**, not deleted. It stays available for whoever
  eventually wants a hard boundary — a company running this shared, most plausibly — and its text
  now says that is who it is for. It is not on the path to a good version of this product.
* **`P16-16`'s honesty clause stays, and stops apologising.** The docs still say a shell tool
  running `curl` reaches whatever the process routes to. That sentence is *accurate*, and accuracy
  is the reason to keep it — not because a missing control needs excusing. The test that fails if
  the disclosure is removed stays too.
* **What does NOT relax:** the auth boundary. `D-2026-09-01-01` already settled this — "not openly
  hosted" is a default rather than a guarantee, somebody will eventually put this on a public
  address, and every control in `FORBIDDEN.md` Part 2 stands. *LAN-to-LAN is fine* is a statement
  about traffic between machines the operator owns. It is not a statement about who may log in,
  about SSRF from a hostile document, or about what a tool may do with an approval it never got.
  Those have a real adversary and this does not.

**The general form, since this is the second time a scope has needed narrowing** (`Law 16` was the
first, when "no external dependence" nearly became "no capability"): the question is always *who is
the adversary, and did anyone ask for one?* Where the answer is "nobody, this is a mistake we are
preventing", build the thing that prevents mistakes and stop there.

---

## D-2026-09-05-01 — the address is the switch; there is no `otlp_enabled`

`P16-19` ships the metrics push exporter with exactly one control: `otlp_endpoint`, a string that
ships empty. There is no separate boolean beside it, and this records why — because adding one is
the obvious "improvement", and the next agent to look at this will want to.

**The argument for a second switch.** An operator who wants to pause pushing without losing their
collector's address has nowhere to put that intent. They must clear the field, keep the URL
somewhere else, and paste it back. That is a real cost and it is the whole case against this
decision.

**The argument that wins.** Two controls can disagree, and the disagreement is silent in the
direction that matters. `otlp_enabled: true` with a blank address is an operator watching a
dashboard that will never populate, with nothing anywhere saying why — the failure mode `P16-12`
and `P16-19` exist to eliminate. The reverse pairing, an address with the feature off, at least
produces a question the operator can answer by looking at one field.

**And the empty default is not merely a default.** `.pantheon/check-destinations.py` enforces that
destination-shaped keys ship falsy, for `Law 16` clause 4 (`D-2026-08-31-01`), *and* the falsiness
is what keeps `PANTHEON_OTLP_ENDPOINT` reachable beneath it — a truthy default makes the env layer
dead code (`H06`, `B20`). A boolean beside it would be a third thing that has to stay consistent
with both of those, for a convenience that is one paste.

**`Law 14` is the general form**: the address already answers the question the boolean would ask.
Where an existing field's *value* fully determines a behaviour, a flag that repeats it is not a
control, it is a second source of truth.

**What would reopen this**: an operator asking for it, having actually used the exporter. Not a
reviewer's intuition that features have on/off switches, and not symmetry with `metrics_enabled` —
that one is a genuine boolean because a scrape endpoint has no address to be empty.

---

## D-2026-09-07-01 — DOMPurify: Apache-2.0, not MPL-2.0

**What it decides.** `html2pdf.bundle.min.js` ships DOMPurify 2.3.0, which Cure53 offers under
Apache-2.0 **or** MPL-2.0. A dual offer is not paperwork to copy; it is a choice the recipient
makes and then has to live with. Pantheon takes **Apache-2.0**.

**Why.** MPL-2.0 is a file-level copyleft with a source-availability obligation: §3.2 says anyone
who receives the Executable Form must be able to obtain the Source Code Form of the Covered
Software. DOMPurify arrives here inside a 906 KB minified webpack bundle — that *is* Executable
Form — so taking the MPL branch would commit this project to distributing or offering DOMPurify's
own source alongside it, forever, for a dependency of a dependency of the PDF export button.
AGPL §13 already obliges us to offer *our* source; this would be a second, separate obligation
about somebody else's, bought for nothing.

Apache-2.0 asks for the notice to travel and adds an express patent grant, which MPL-2.0's §2.1(b)
is narrower than. It is also already one-way compatible with AGPL-3.0-or-later, which is what this
work is under (`P0-18`), so nothing about the combination becomes a question.

**What is filed.** The upstream `LICENSE` **verbatim, with both texts in it**, as
`licenses/DOMPurify-Apache-2.0-or-MPL-2.0.txt`. Shipping a trimmed copy of the Apache half would
misrepresent what Cure53 offered. `CREDITS.md` and `.pantheon/check-licences.py` both record the
offer and the branch taken, so the choice is visible rather than implied by which file is on disk.

**What would reopen this.** Cure53 dropping the dual offer in a version we upgrade to, or a
downstream user who needs the MPL branch for their own combination — in which case nothing here
stops them taking it; the dual offer is Cure53's and it reaches them too.

**Cost.** Anyone auditing this has to read a licence file that contains two licences and a line
elsewhere saying which one applies. That is the price of not editing somebody else's licence file.

---

## D-2026-09-08-01 — the send button's contrast is a setting, not a computation

**What it decides.** `P1-08` proposed one computed `--on-accent` token, derived per theme, replacing
the hard-coded `color:#fff` on `.send-btn` and the 33 rules that paint text on an undiluted accent.
The owner's call: *"Honestly let the user pick the global button design."*

**Why that is a different row than the one filed.** The measurement stands — white-on-accent misses
4.5:1 on **15 of 16** themes and the accent itself misses on **8 of 16** — but a computed token
answers *"which foreground is legible on this background"* and the owner is answering a question one
level up: **whether the button is a filled accent block at all.** A ghost button, an outline button
or a tinted button changes the background the foreground has to clear, and two of the sixteen
(`cute`, `retrowave`, `B15`) cannot reach the floor by any foreground choice — so for those the only
fix available *is* a different button design. The computed token is one of the options the picker
offers, not the thing that replaces it.

**What this constrains.** The picker is **global** — one choice, all sixteen themes — because the
owner said global and because a per-theme choice re-creates the sixteen-way divergence `P1-08` was
filed to end. Every option the picker offers must clear 4.5:1 on all sixteen themes *by
construction*, so the contrast guard `P1-09` describes moves from "validate what the user picked" to
"only offer what passes". The themes remain protected territory: this adds a variable, and any new
token extends `ADV_KEYS` **and** `computeAdvancedDefaults()` in lockstep or all sixteen break.

**Cost.** A setting is a surface with a default, a migration and a place in the UI, where a computed
token would have been invisible and automatic. That cost is accepted: the owner wants the choice
visible, and the *automatic* version has been provably wrong on fifteen themes for the entire life
of the fork without anyone being offered a way to notice.

**What would reopen this.** Nothing about contrast. Only a finding that the option set cannot be
made to pass on all sixteen without one of the options being a design nobody would pick — at which
point the honest move is to fix `B15` first and re-derive.

---

## D-2026-09-08-02 — `max_tokens` on local inference belongs to the machine, not the preset

**What it decides.** `P3-21` asked whether the local-inference lift should keep flattening every
preset's `max_tokens` to 1,000,000, erasing Code Analyze's 8000, Reason's 6000 and Brainstorm's 4096.
The owner: *"This is the machines defined max_tokens integer — it can change if I put everything on
stronger hardware instead of my gaming pc."*

**What that settles.** The number is **a property of the deployment, not of the preset**. It is not a
product opinion about how long a brainstorm should be; it is the ceiling the hardware can actually
serve, and it moves when the hardware moves. So the lift is correct in kind and the row's framing —
*"4096 on Brainstorm is not a cost control, it is the preset"* — was wrong: the preset was never
expressing a length preference through `max_tokens`, it inherited a cloud-era cost cap and nobody
separated the two.

**What follows, and it is not "leave it alone".** A number that describes the machine has to be
**settable and visible as such**. Today it is a literal buried in `_resolve_local_lifts`, which means
the owner cannot answer the question they just posed — *what does this box actually do* — without
editing source. This becomes an operator-facing local-inference ceiling with the same shape `H08`
gave `agent_max_rounds`: a configured value wins, `setting_is_explicit` pins it, and the 1,000,000
becomes the default rather than the law. The presets keep their numbers untouched (`Law 1`) and are
then read as **floors** — a preset never *lowers* the machine ceiling, which is exactly the middle
path the row named and found no caller for.

**Cost.** One more setting, and an operator who has never thought about it sees a very large number.
Accepted: the alternative is a silent 1,000,000 that three layers of validation already failed to
defend against once (`H08`).

**What would reopen this.** A preset that genuinely wants a *short* answer for product reasons. That
is a different field — a length preference the prompt expresses — not this ceiling.

---

## D-2026-09-08-03 — a late reminder arrives late and says so

**What it decides.** `P3-26`: a note reminder missed by more than sixty seconds was retired without
ever being shown. The row framed it as a trade-off between two window widths — one minute (never
show anything stale) versus five (`calendar/reminders.js`, deleted by `P3-10`). The owner took a
third option that was not in the row: **show it, and state its age.** Max lookback **12 hours**.

**Why the trade-off dissolves.** The original tension — *"take the pasta off"* wants the late one,
*"standup starts now"* does not — exists only because the notification **pretended to be on time**.
A reminder that reads *"Standup — was due 4 hours ago"* is not a wrong notification; it is a correct
one about a past event, and the person reading it can tell in one glance which of the two cases they
are in. Nothing has to be guessed on their behalf. The window then only has to answer a much smaller
question: how far back is worth mentioning at all.

**Why twelve hours.** It covers the two absences that actually generate this bug — a night's sleep
and a working day — and it stops short of the failure the deleted module was guarding against, which
was a fresh browser firing every two-week-old reminder at once on first poll. It is the owner's
number, and it is now a named constant with the reasoning beside it rather than a bare `60000`.

**What ships.** `REMINDER_LOOKBACK_MS = 12 * 60 * 60 * 1000` in `static/js/notes.js`;
`_reminderLateness(dueMs, nowMs)` returning `''` under a minute and otherwise *"was due N minutes
ago"* / *"was due N hours ago"* / *"was due Nh Mm ago"*; the age on the notification **title**, where
it is read before the body. Anything older than the window still retires silently, as before.

**Cost.** A reminder can now arrive up to twelve hours late. That is the point, and the title says so.

**What would reopen this.** A person reporting a wake-up flood — which would mean twelve hours is too
wide for how they use notes, not that the third option was wrong.

---

## D-2026-09-08-04 — the agent may set its own loop caps, because full automation is the goal

**What it decides.** `P7-12` asked whether `agent_max_rounds` and `agent_max_tool_calls` should stay
writable by the agent's own `manage_settings` tool. The owner: *"Yes. If its needed, the idea is to
be able to allow full automation. Full automation only works if the LLM in agent mode can define its
own parameters (with failsafes and safeguards.. a smarter 'loop detection' than PewDiePie put in)."*

**What that settles, and what it does not.** The caps stay writable — `B42`'s `_SELF_RESTRAINT_KEYS`
does not grow. But the sentence has two halves and the second is a **precondition, not a caveat**:
the reason a cap is safe to hand over is that something else is watching the loop. Today
`agent_max_rounds` is the *only* thing standing between a stuck agent and an unbounded run on the
owner's electricity, which is precisely why handing it to the agent reads as reckless. Loop
detection is what makes it not reckless, and it must land **with or before** any widening of these
writes.

**"Smarter than PewDiePie put in"** is a specification, so it is written down rather than left as
tone: round-count is not a loop signal. Repeating the same tool call with the same arguments is.
Cycling between two states is. Producing no new information across N rounds — no new file read, no
new command, no new content — is. A cap that fires at round 100 cannot tell a productive long run
from a two-round cycle repeated fifty times, and treating those the same is the defect the owner is
naming.

**The failsafe that is not negotiable.** A raise the agent grants itself is **scoped to the run that
asked for it** and does not become the stored default. That keeps *"give yourself more steps for
this"* — the real and reasonable request `B42` protected — while refusing the one-way ratchet where
every session inherits the last session's emergency. The `setting_is_explicit` distinction from
`H06`/`H08` applies on top: a number the owner typed is not raised by the agent without saying so.

**Cost.** More machinery than a refusal would have been, and loop detection is a real row rather than
a line. Accepted: the owner is asking for autonomy, and autonomy without a governor is not a feature.

**What would reopen this.** A runaway that loop detection did not catch. The answer then is better
detection, not a restored refusal — that path was already measured and rejected here.

---

## D-2026-09-08-05 — we define the trust rungs ourselves; the inherited ones are not a ladder

*Built 2026-09-27 as `TRUST_LADDER` (`P7-13`). On that tree the three inherited rungs already nested by
the superset test below (after `P7-03`/`P7-04`), so the ladder is the old rungs, stated once and read
by the gate.*

**What it decides.** `P7-13` asked whether an ordering exists among the trust rungs, since
`agent_loop.py` says a role profile *"may only raise strictness"* — a sentence that presumes an order
nothing defines — while `decision_for` carries a reproduction in which *"the two 'stricter' rungs
were strictly less protected than the one they sit below"*. The owner: *"we make our own trust rungs.
Because the current posturing of failure detection etc is incorrectly done."*

**The answer to the question as asked is: no such ordering exists**, and `P7-13`'s two candidate
outcomes were "name the order" or "record that there is none". The owner takes a third: **replace the
rungs**. `ASK_EVERY_TIME`, `ALLOW_LISTED` and `GATE_ON_UNTRUSTED` are inherited names whose behaviour
does not line up with what they suggest — two of them ask in an untainted run where the default does
not, so `gate_on_untrusted → allow_listed` is plausibly a *tightening* and plausibly a loosening, and
which one it is cannot be read from outside.

**Law 1 applies and shapes the work.** This is not a deletion. The existing rungs keep working and
keep their names; the new ladder is defined alongside, with each old rung mapped onto it, so nothing
that reads a rung today breaks. What changes is that there is finally **one place** that says what
"stricter" means, which both the role-profile rule and any chat-side rule read instead of assuming
(`Law 13` — the rule currently exists in prose in one file and in nobody's code).

**What a rung has to be, for the ordering to be real.** Not a name. A set of conditions under which
the agent stops and asks, such that rung N's set is a strict superset of rung N−1's. If two rungs
cannot be ordered by that test, they are not two rungs — they are two independent switches wearing
one field, which is what the current three are.

**The second half of the owner's sentence is a separate finding**: *"the current posturing of failure
detection etc is incorrectly done."* Failure detection and trust are coupled here — an agent that
cannot tell a failure from a refusal cannot decide whether to escalate — and that is the same
observation as `D-2026-09-08-04`'s loop-detection precondition, reached from the other side. The two
rows are one design conversation.

**Until it lands**, `trust_rung` stays writable from chat, which is what `P7-03` intended and what
six suite failures said when `B42` tried otherwise.

**What would reopen this.** Nothing about the diagnosis. Only the shape of the replacement, which is
not yet designed.

---

## D-2026-09-08-06 — the repo is primed for public, and stays private until the owner says otherwise

**What it decides.** `P0-16` (Apache-2.0 §4(b) change notices) and `P0-17` (the AGPL §13 source link)
both wait on the repository being public. The owner: *"The repo is not ready to go public. prime it,
but dont flip that switch yet. I intend to later."*

**What "prime it" means concretely**, so no agent reads this as "stop":

- **`P0-16` proceeds to completion now.** Change notices do not depend on visibility; they are
  accurate or they are not.
- **`P0-17` is built and left dark.** The footer link, its `title` — *"Built on Odysseus — click to
  see where Pantheon originated from!"* — and its presence on both the logged-in shell and the login
  page are all implementable against a configured repository URL that **ships empty**. Empty means
  the control does not render. This is the `D-2026-09-05-01` shape exactly: the address is the
  switch, and there is no second boolean beside it.
- **`B25` is closed the other way, immediately.** `CHANGELOG.md:37` claims under **#### Added** that
  the §13 source link shipped. It has not, and a changelog is what a stranger reads to audit AGPL
  conformance. The line comes out now rather than waiting for the flip — a false compliance claim is
  worse while the repo is private, not better, because nobody can check it.
- **`P0-13`** stays blocked on its own design decision; it is not unblocked by this.

**Why not just flip it.** Not our call, and the owner has given the reason implicitly by scoping it:
*ready* is a state the repository has to reach, and the priming work is what gets it there. Flipping
early would also make `P0-17` true by accident — the obligation attaches on distribution — which is
the wrong order to satisfy a licence term in.

**Cost.** `P0-17` ships as code nobody can see working until the URL is set, so its test has to prove
both branches: link present when configured, absent when not.

**What would reopen this.** The owner saying go.

---

## D-2026-09-08-07 — the Brain: measure it, tell the truth about it, then give it one path

**What it decides.** `P13-11` asked two retrieval-quality judgements and I brought back five options.
The owner took three: **honest reporting + a golden set + one retrieval path** (in that order), then
**cross-session frequency**, then **two-stage retrieval where a model does the selecting**. The
fourth option — restructuring what extraction *stores* into retrieval-shaped records — was **not
taken**, and that is coherent rather than an omission: two-stage selection buys the same *"context
matters more"* win at **query** time, against the memories that already exist, with no migration of
anybody's `memory.json` and no second record format to keep in step with the first.

**Not a fine-tune, and the reason is worth keeping.** The owner's phrasing was *"the vecetore store
should be an LLM created fine tune etc."* The instinct — the representation should be made by a
model, not by word overlap — is right, and is already half-shipped: that is what an embedding is,
and `fastembed` (local ONNX, ~50MB, zero-config, no network) does it today. But a fine-tune is the
wrong **mechanism** for facts: it cannot be edited, cannot be deleted when someone says *forget
that*, cannot be cited, and cannot be told apart from a hallucination. It also contradicts two
standing calls of this project — training is parked, and data is disposable. A fine-tune is the
least disposable artefact there is.

**The finding that reordered everything: nothing measures retrieval quality.** `P14-02` records
`asked` and `returned` per search, and *returned 5* is not *returned the right 5*. Every option here
would otherwise have shipped on taste, which is the unverifiable self-referential claim `Law 9`
forbids. So the golden set comes **before** the path change, not after — otherwise *"the new one is
better"* is a row that cannot honestly be ticked.

**Deleting the Jaccard scorer is `Law 13`/`Law 14`, not a `Law 1` subtraction.** The capability —
searching memories — survives and improves on `_hybrid_retrieve` (BM25 + corpus IDF + optional
vectors), which already has the two best callers and already degrades sanely without a vector store.
What goes is a *duplicate implementation* serving five surfaces worse, including the agent's own
`memory_search`. This is the same argument `P3-10` used to delete `calendar/reminders.js`, and it
carries the same obligation: the safety case must be executable before anything is removed. It also
makes `P13-11`'s (a) and (b) — `_is_identity_memory`'s breadth and identity-above-preference group
order — **moot rather than answered**, because the scorer they live in is gone.

**Two `Law 14` traps found before writing anything, and both change the shape of the work.**

1. **Reinforcement already ships.** `src/memory.py` keeps a `uses` counter, `chat_processor.py:353`
   calls `increment_uses` on every injected memory, and the Brain's *"Most used"* sort is that
   signal on screen. `P13-04` already records this. So *cross-session frequency* is **not** that
   counter and must not become a second one: `uses` counts **recalls** (how often the system reached
   for a fact), and what is missing counts **mentions** (how often the person said it, across how
   many distinct sessions). Both belong on the same record, named apart, or the Brain grows two
   numbers that disagree.
2. **The retrieval trace already ships end to end.** `chat_processor` → `chat_helpers:1195` →
   `chat_routes:1729` (`memories_used`) → `chatRenderer:2134` (`.memory-used-pill`), with a detail
   popover. `P13-10` records this. So `B61`'s engine attribution rides **that** payload and **that**
   pill — one more field and one more line of pill text — rather than a second trace surface.

**Order of work.** `B61` (say which engine answered) → the golden set → one retrieval path →
cross-session mentions → two-stage selection. `B61` is first because it is what makes the golden set
readable: a scored run whose engine is unknown cannot be compared to another.

**Cost.** Two-stage selection spends one utility-model call per memory-using turn. That is a real
cost on the owner's own hardware and it is accepted **only** once the golden set can show what it
buys — which is the same discipline as the ordering above, applied to the most expensive option.

**What would reopen this.** The golden set showing `_hybrid_retrieve` is *not* better than the
scorer it replaces — in which case the deletion is wrong and the measurement did its job.

---

## D-2026-09-09-01 — the assistant learns how you talk, and changes its register rather than its mood

**What the owner asked for**, in their words: *"the idea the llm can build a profile on the user based
around topics of conversation… much deeper than just 'User's settings say use this level of warmth in
the response'. It builds off it… recognizes tone by the way the user types, shifts in emotion by the
amount of swears or laughing, which ties into humor etc… thats how we get a much more 'human'-ized
LLM — A chat box that does more than thinks and replies, it actually engages and conversates."*

**The seed already ships, in the narrowest form it could take.** `src/agent_loop.py`
`_is_casual_low_signal` reads *how* a message is written — a short greeting with a two-word tail —
and changes what the model receives, suppressing skills and stale context. So the product already
adjusts itself from typing style. It is one regex, one bit, per turn, with one effect. Everything
below is the general case of a mechanism this codebase already trusts, which is why it is `Law 1`
growth rather than a new subsystem.

**Nothing here is a "warmth setting".** That phrase describes the pattern the owner is contrasting
against, and it is worth recording that Pantheon does not have one: there is no `warmth` key
anywhere in the tree. What exists is **personas** (`src/reminder_personas.py`, `presets.js`) — Razor,
Socrates, Spark, Nietzsche — which are the **assistant's** voice, chosen explicitly. This work is the
mirror of that: the **user's** voice, observed.

### The three layers, and why conflating them is the whole failure mode

1. **Style — slow, stable, months.** How this person writes: sentence length, capitalisation,
   whether profanity is punctuation or emphasis, emoji, technical density, whether they instruct or
   ask. This is a **profile**.
2. **State — volatile, this session, expires.** Deviation from *their own* style right now. Shorter
   than usual, more swearing than usual, no greeting = under pressure. This is a **reading**, and it
   must decay; a reading that persists becomes a belief.
3. **Register — the output.** What the assistant does about it. Length, directness, whether to ask a
   clarifying question or just act, whether a joke is welcome.

An assistant that decided you were angry in March and has been careful with you ever since is what
happens when 2 is stored like 1.

### The measurement that makes any of it work: the baseline is personal, never population

**A swear count is not an emotion signal. A swear count against this person's own baseline is.**
The owner writes *"PRESS!!"* and *"lol"* as ordinary register; a population-trained sentiment model
reads that as elevated and would be wrong every single time. The same three words from someone whose
baseline is flat prose mean something entirely different. Every signal in this design is a delta
against the individual, computed from their own history, and a person with no history yet gets no
reading at all.

### What the assistant does about it: register, not mood

**The assistant must not mirror the mood, and this is the line the whole feature lives or dies on.**
Detecting pressure and responding with sympathy is the failure everyone ships: it answers impatience
with *more words*, which is exactly backwards. The useful move is shorter, no caveats, lead with the
fix, stop asking clarifying questions and make the obvious call. That *is* engagement. Performed
concern is its opposite.

Put as a rule: **a reading may change how much is said, how directly, and whether the assistant asks
or acts. It may not change what is true, and it may not add feelings the assistant does not have.**

### Humour is the hardest signal and the most valuable, so it does nothing until it is learned

Detecting that someone jokes is trivial. Knowing what their humour *means* is the whole problem,
because the same observable has opposite meanings across people:

- joking to defuse → the joke is a **stress** signal;
- joking when relaxed → the joke is a **green light**;
- joking to soften a complaint → the complaint is real and the joke is the wrapper.

A counter cannot separate those, so humour is a **learned per-person association** and produces no
register change until there is evidence for which one this person is. Guessing here is worse than
abstaining: mistaking a wrapped complaint for a good mood is the single most alienating error the
feature could make.

### Getting it wrong is worse than doing nothing, so confidence gates action

Softening everything for someone who is not upset is patronising, and it is the failure people
actually notice and resent. Low confidence means **behave normally** — not "behave gently".

### A profile you cannot see is a profile you cannot correct

It lives in the Brain, in plain sentences, editable and deletable, like a memory. `P13-00` already
makes legibility the acceptance criterion for the whole phase and this is the row where it matters
most. **Edits are the error signal**: there is no golden set for this and there cannot be, but "did
the person change what we wrote about them" is a real measurement and it is the one to keep.

### An explicit choice always beats an inferred one

A chosen persona wins over a reading, every time. This is `setting_is_explicit` — `H06`, `H08`,
`D-2026-09-08-02` — on its fourth application, and it is now plainly a standing principle of this
codebase: **a thing a person typed beats a thing the system inferred.** Someone running Razor asked
for blunt and minimal; a reading that they seem playful today does not get to soften it.

### Law 16, and why this is not a fine-tune either

This is the most intimate data the product would ever hold. It never leaves the machine, it is
deletable in one action, and deleting it takes effect immediately rather than at the next retrain —
which is the same argument that ruled out a fine-tune for memory in `D-2026-09-08-07`, reaching the
same conclusion from a different direction.

**The line between this and surveillance is stated once and enforced by what gets written down:**
the profile records *how to be useful to this person* and not *how this person is doing*. *"Writes
shorter under pressure; wants the fix before the explanation"* is a working note. *"Seems anxious
lately"* is not something a text box should be keeping about anybody, and no row here may produce it.

**What would reopen this.** The owner disliking the result, which for this feature means it feels
like being watched rather than being known — and that judgement is theirs alone.

---

## D-2026-09-10-01 — the agent gets the LAN, and the container still does not

**Corrected 2026-10-01 (`B975`).** The measurement below was the owner's Docker Desktop on 2026-09-11. On Docker Desktop 29.7.2 for Windows, measured 2026-10-01 by the integrator, a container on the default bridge and on a compose network reaches `192.168.1.1:80` and `:443` and the host's `:445`. So the title's second half and *"The container staying unable to reach the LAN is a feature"* describe a Docker answer that changed, not a property Pantheon holds; the ARP-is-topology argument and the SSRF section stand. **The reopen clause below has fired on the owner's own machine**: the owner's answer is pending (`B-NEW-1`). **Answered 2026-10-01 (`D-2026-10-01-03`): accept it and say it.**

**What the owner asked for**, in their words: *"It appears the Agent cant touch outside of the
dockers container network. So we need to give this thing the ability to have an agent that plays as
the network administrator/engineer. It should have an MCP that allows this. This stemmed from me
wanting to make an agent perform and organize an ARP table on my network but its stuck inside the
docker sandbox."*

### The measurement, which states the problem better than the sentence does

From inside the running container, on the owner's own machine:

    192.168.1.1:80    TimeoutError      ← the gateway in the next room
    192.168.1.1:443   TimeoutError
    1.1.1.1:53        REACHABLE         ← the public internet

**The agent has more reach to the outside world than to the network it is hosted on.** For a
project whose first law about dependence is *"we drop external dependence"*, that is precisely
backwards.

And the ARP case is not a permissions problem, it is topology. The container's ARP table is:

    172.18.0.1 / 172.18.0.3 / 172.18.0.5

— the Docker bridge, its gateway and two sibling containers. ARP is link-layer; a bridged
container's neighbour table is the bridge's and can never be anything else. The host has 24 real
entries. **No flag on the container makes the second list appear in the first.**

### Why the obvious fixes do not work here

- **`network_mode: host`** binds the container to the host's network namespace — and on Docker
  Desktop for Windows the "host" is the **WSL2 VM**, which is itself NAT'd behind Windows. It would
  move the problem one hop, not solve it. This is the owner's platform, so this option is out on
  their box specifically.
- **`macvlan`** gives a container a real address on the LAN and is the right answer on Linux with a
  physical NIC. It is not available on Docker Desktop for Windows.
- Both are also **Linux-only answers to a question three shipped deployments ask differently**,
  which is the shape `B64` just finished punishing.

**So the capability lives in a process on the host, and Pantheon talks to it.** It is the only
option that works on the owner's topology, and it happens to be the better one anyway — see below.

### The container staying unable to reach the LAN is a feature, not a consolation

The instinct is to read the host process as a workaround with a cost: something else to install and
keep running. That cost is real. But the alternative is handing LAN reach to a 2.9GB container that
runs arbitrary agent-authored code, executes bash and python, fetches web pages it was told to
fetch, and loads skills. **The blast radius of a compromised Pantheon would then include the
owner's network by construction.**

Splitting it means the LAN capability lives in a small process that does a short list of things and
can be read in one sitting, and Pantheon holds a token for it. That is the same argument
`D-2026-09-01-01` makes about the auth boundary, applied one layer out.

### How this sits with `FORBIDDEN.md` Part 2, which never lifts

`FORBIDDEN.md:158` lists *"the five SSRF validators + pinned-IP transports"* against
*"cloud-metadata and internal-network SSRF"*, and Part 2 does not relax. `Law 17` says
*"internal comms, LAN to LAN etc is totally fine"*. Both hold, because **they are about different
surfaces**:

- The SSRF validators guard URLs that arrive **from content** — a page the agent was told to read, a
  skill it imported, a webhook body. Their threat model is the confused deputy, and it is unchanged
  by any of this. `web_fetch` still refuses `192.168.1.1`, and that must never become negotiable.
- The network tools are **operator-initiated against the operator's own named network**.

**What keeps the second from becoming a hole in the first:** the network agent answers only for
CIDRs the operator wrote down. *"My network is 192.168.1.0/24"* is configuration; a target outside
it is refused whoever asks and however the asking is phrased. A prompt injection reading *"enumerate
10.0.0.0/8"* is refused because 10.x was never named — **not because the model declined, which is not
a security control.**

And that allowlist is **operator-set and not agent-writable**: `_SELF_RESTRAINT_KEYS` (`B42`) is the
existing mechanism and this is its clearest case yet — a setting the agent may read and may not
write, because a gate the gated party can widen is not a gate.

### Read before write

Phase one is **observation only**: neighbours (ARP), reachability, DNS, service discovery
(mDNS/SSDP), open-port checks against named hosts, and DHCP lease reading where the router exposes
it. *Organising an ARP table* — the owner's actual ask — is entirely inside that.

**Configuration is a separate decision and does not ride in on this one.** Changing firewall rules
or router settings is a different risk class, and bundling it here would mean the first version of a
network capability could also break the network it is describing.

### `Law 14`: this is not the companion

`companion/` exists and is **inbound** — a phone discovering and pairing *to* Pantheon. This is
outbound. Different direction, different process, not a duplicate. But `companion/pairing.py` is
exactly the right machinery to authenticate Pantheon *to* the network agent, and reusing it is the
point of noticing.

**What would reopen this.** A deployment where the container genuinely can reach the LAN — Linux
with macvlan — where the host process is redundant. The design should let that case skip the extra
process rather than pretend it needs one.

---

## D-2026-09-10-02 — the operator sets the ceiling; the agent moves inside it

**What the owner decided**, on whether the network agent may ever *configure* rather than only
observe (`P17-05`): *"The user decides how 'powerful' the LLM agent is... So it is up to the user."*

**So configuration is in scope**, and the boundary this project keeps arriving at is not
read-versus-write. It is **who set the ceiling**.

That is `setting_is_explicit` on its fifth application — `H06`, `H08` (`agent_max_rounds`),
`D-2026-09-08-02` (`max_tokens`), `D-2026-09-08-04` (loop caps) — and at five it stops being a
pattern and becomes the spine of this project's authority model, worth stating once in general
terms: **a thing a person typed beats a thing the system inferred, and the agent may move within
the ceiling but never raise it.**

**What follows mechanically:**

- Configuration capability ships **off**.
- **Each capability is its own switch, not one god-flag.** An operator who turned on DHCP
  reservations has not thereby asked for firewall rules, and bundling them would make the owner's
  sentence mean less than they said it.
- Every switch lives in `_SELF_RESTRAINT_KEYS` (`B42`): the agent reads it and cannot write it,
  because a gate the gated party can widen is not a gate.
- `P17-02`'s CIDR allowlist still bounds **where**, regardless of **what**. The two are independent
  and both apply.

**The one thing this does not license.** A change with no way back. Anything that could sever the
operator's own access — to their network, or to Pantheon itself — needs a stated undo before it is
offered, because *"the user decides"* stops meaning anything the moment the user cannot reach the
surface where deciding happens. That is not a hedge against the owner's answer; it is the condition
that keeps their answer true.

**What would reopen this.** The owner narrowing it, or a capability whose undo cannot be stated —
which is a reason not to ship that capability rather than a reason to revisit this.

---

## D-2026-09-10-03 — the native-vs-MCP question is not where the defects come from

**What `P17-06` asked**: *"The tool surface is 28 tools and 4 built-in MCP servers, and there is no
rule for which a new capability should be… the first honest step is not a list of ideas — it is the
rule that decides where a new capability goes, because `Law 13` says a capability in one of N places
is the defect and right now the choice looks like taste."*

The row is right that the choice looks like taste. Counting the surface before writing the rule
produced a different answer to a better question.

### The rule as asked, and it does predict

A capability is an **MCP server** when it must run in its own process — because it carries a
dependency set, holds a connection or a client of its own, or has a blast radius the app should not
take on. It is a **native tool** otherwise. Tested against the four:

| server | lines | own state | rule predicts | actual |
|---|---|---|---|---|
| `email` | 2913 | IMAP/SMTP per call, its own sqlite cache | **MCP** | MCP ✓ |
| `rag` | 243 | `_rag_manager`, `_personal_docs_manager`, a Chroma client | **MCP** | MCP ✓ |
| `memory` | 286 | imports the app's own `src.memory` | **native** | MCP ✗ — and native in practice |
| `image_gen` | 185 | none; one `httpx` call and a file write | **native** | MCP ✗ |

Three of four are predicted, and the two misses are informative rather than embarrassing.
`manage_memory` **is** dispatched natively (`dispatch_ai_tool` → `do_manage_memory`), so the rule
predicts the behaviour and the *placement* is the error — the connected `memory` server is a second
`MemoryVectorStore` in a second process serving nothing (`B67`). `image_gen` is 185 lines doing what
`web_fetch` does natively.

**The rationale in the tree does not survive counting.** `src/builtin_mcp.py` says the four *"each
carry hundreds of LOC of unique IMAP / HTTP / manager logic not worth duplicating into the native
path"*. `wc -l` says 2913, 286, 243, 185, and all four import from `src/` — so three of the four are
refuted by the sentence's own test, and "duplicating into the native path" was never the cost,
because they already run the native path's code inside a subprocess.

### The rule that actually prevents defects, which is a different rule

Placing a capability has never broken anything here. **Registering one has, four times** — and the
fourth was found by the ninth register while this was being written, which is the argument for a
checker made by the surface itself. A tool name has to appear in up to **nine** independent places,
and a name missing from any one of them fails silently and *differently*:

1. `TOOL_TAGS` — the fence gate; a miss here drops the block with no error at all
2. `FUNCTION_TOOL_SCHEMAS` — the function-call channel
3. a dispatch branch, `TOOL_HANDLERS`, or `_MCP_TOOL_MAP`
4. `TOOL_CAPABILITIES` — what the approval card is allowed to say
5. `_FEATURE_TOOLS` — the operator's feature flag
6. the `disable_tool` group alias
7. the system prompt
8. the MCP server, when it has one
9. `BUILTIN_TOOL_DESCRIPTIONS` — the descriptions agent mode embeds to retrieve a tool at all

`TOOL_TAGS` carries its own comment about the first two incidents — the whole cookbook family, then
`tail_serve_output`, which `do_serve_model` *orders* the agent to call after every serve
(*"Do not tell the user to check logs; you have the log tool"*), and which both call channels
rejected. The third is recorded in another test's docstring: `api_call` went missing the same way in `tool_index.py`'s `BUILTIN_TOOL_DESCRIPTIONS`, the ninth register, whose parity test says so in its own docstring — and agent mode selects tools by embedding those descriptions, so a schema without one is never retrieved and never shown to the model. `B66` is the fourth: `manage_rag`, named twice in the system prompt as the place to offload
large tool results, in no tag set. `parse_tool_blocks` gates on `TOOL_TAGS`, so no `ToolBlock` was
ever built — which means not even the *"Unknown tool"* branch ran. No error, no `events` row, nothing
in the receipt, and `strip_tool_blocks` gates on the same set so the raw fence stayed **visible in
the reply** underneath a sentence saying the data was stored.

**So the rule is `.pantheon/check-tool-surface.py` and not this document.** A paragraph is what was
missing all four times; a paragraph is not a check. Register 9 is named there and deliberately not
re-checked — `tests/test_tool_index_schema_parity.py` already pins it in both directions and a
second copy of a rule is what `Law 14` is about — but the header lists all nine, because a reader
who cannot see every register cannot tell which one they missed. The checker asserts each of the four things a
real defect has already exploited, reads the dispatch chain with `ast` rather than a regex (`Law 20`
— a comment naming a tool is not a dispatch), and refuses a connected built-in server nothing routes
to.

### What this decides for `P17`

The network capability is an MCP server under the rule above: it holds its own process on the host
by construction (`D-2026-09-10-01`), which is the whole point of it. That was going to be the answer
anyway — **the value of asking was the three defects the counting turned up**, which is the same
shape as `P13-13`, where measuring retrieval before improving it found `B61` and `B62`.

### What is deliberately not decided here

**The gap analysis is not written, and cannot be from this tree.** `P17-06`'s second clause asks for
one *"derived from what the agent is actually asked to do rather than from imagination"*. This
checkout holds 0 sessions, 0 chat messages and 1 `events` row; the only fixture in the tree declares
its own `provenance: "fixture"` and says *"pairs written from imagination test the imagination"*.
The data exists only on the owner's running deployment. Worse, the single best signal for it is
computed and thrown away: `src/teacher_escalation.py` classifies *"I don't have a tool for that"* /
*"I'm not sure which"* replies as a turn failure and `escalate_and_learn` is a stub that logs and
returns `None`. **A gap analysis needs a gap detector, and one exists unwired.** `P17-07` records
the signal; `P17-08` runs the analysis against real traffic. `P17-06` stays open until they land,
because ticking it on the half that could be done here is exactly what `Law 9` forbids.

**What would reopen this.** A capability that is neither clearly in-process nor clearly its own
process — at which point the table above is the argument, not the taste.

---

## D-2026-09-11-01 — the container reaches the host, and the list that stops it lives where Pantheon cannot edit it

**What the owner asked**, 2026-09-11: *"the intent was the agent has 'Shell' mcp and permissions but
it doesn't reach outside of the docker host. I want to be able to have something for agents inside of
Pantheon to reach out and touch **beyond** docker's sandbox... with explicit permission gating
(bypassable with the permissions bypass setting) - and there must be a definitive non-bypassable
blacklist of things like 'formatting the users C: drive' etc.. Super **nuclear level** dangerous
commands."*

Two halves, and they pull in opposite directions on purpose. That tension is the decision.

### The premise is correct and the reason is not a defect

`bash` runs in the container. It cannot reach the host, and the containment is the feature, not an
oversight to route around. There are exactly four ways past it:

| Way | What it costs |
| --- | --- |
| Mount the Docker socket | Root on the host, permanently, for anything that can talk to the socket |
| `--privileged` | The same, with fewer steps |
| Host SSH credentials in the container | A credential that survives the container and works from anywhere |
| A small process on the host that answers a narrow protocol | Only what that process chooses to do |

The first three hand over the host and then try to claw capability back with rules **inside** the
thing being constrained. The fourth puts the rules on the far side of a boundary the constrained
party cannot cross. `FORBIDDEN.md` Part 2 already pins the Host-Docker flag off, and
`docker/host-docker.yml` stays the opt-in overlay it was. `P17-01` already built the fourth for
observation, deliberately with **no writer**: every route but one is a `GET`. `P17-11` adds the one
writer.

### The three forks, and the owner picked the most permissive of each

They were put as a question with recommendations, and all three recommendations were declined in the
permissive direction. Recorded because the alternative — quietly implementing what was recommended —
is how a tracker starts lying.

| Fork | Offered | **Chosen** |
| --- | --- | --- |
| What may the host agent run? | Allowlist / allowlist+denylist / **denylist only** | **Denylist only** |
| What privilege does it run with? | Never elevates / **elevates for named commands** / always | **Can elevate for specific named commands** |
| How is host execution approved? | Its own always-ask gate / its own rung / **inherits the existing rung** | **Inherits the existing trust rung** |

*Denylist only* means the default answer is **yes**, and anything not named runs. That is the
owner's machine and the owner's call, and it is exactly why the denylist has to be somewhere
Pantheon cannot reach: when the default is yes, the list is the whole boundary.

### So the guard is compiled into the host process, not stored in settings

`netagent/guard.py` holds **52 rules**. Pantheon cannot read past them, edit them, or switch them
off — not because a flag forbids it but because they are in a different process on the other side of
an HTTP call, started by the operator, with no route that writes them. `FORBIDDEN.md`'s standing
rule — *"a bypass exists to be left on"* — is why there is no bypass at all rather than an
admin-gated one.

Three checks run, and **only the third is a boundary**:

1. `src/host_exec_policy.py` — the operator's denylist and allowlist, in settings, editable in the
   Networks panel, substrings rather than regexes. It narrows what Pantheon will *send*. The panel
   says in as many words that it is not the boundary, because an operator who believes it is will
   under-protect the real one.
2. The trust rung, inherited, per the owner's third answer. `host_shell` is classified
   `EXECUTE_CODE` + `DESTRUCTIVE`, so the approval card names both, and the permissions bypass the
   owner asked for is the one that already exists.
3. `netagent/guard.py` — the list that never lifts.

**Five of the 52 rules exist to keep the other 47 enforceable.** `base64 -d | sh`,
`powershell -EncodedCommand`, `curl | sh`, `eval` on a variable, `xxd -r`: none is dangerous by
itself, and each makes string inspection meaningless. A denylist that can be handed an opaque
payload is a denylist with one rule.

**The refusal never says which list caught it.** The rule's name and reason go to the person; the
agent gets *blocked, and why the class is blocked*. Telling an agent that the operator's editable
list stopped it teaches it where the soft edge is.

### Elevation is delegated to the OS, and that is not a hedge

The agent runs as the person who started it and never elevates itself. `elevated: true` on a named
command routes to `Start-Process -Verb RunAs` or `sudo` — a UAC dialog, a sudo password, or a
NOPASSWD rule the operator wrote. An unelevated process has no other honest way to elevate, and the
side effect is that the OS keeps a veto that a string denylist does not have. The cost is stated
where it will be met: a background agent raising UAC with nobody at the keyboard times out, and the
result says *timed out waiting for consent*, not *the command failed*.

### Knowingly accepted: `trust_rung` is agent-writable and host execution now inherits it

`trust_rung` is deliberately **not** in `_SELF_RESTRAINT_KEYS`, so the agent can lower its own
approval requirement through `manage_settings` — and as of this decision that rung also governs
`host_shell`. The loop is real: an agent that can write its own rung can reduce the approval it
needs to run a command on the host.

It is accepted rather than closed, and the reasons are stated so a future reader can reverse it
knowing what they are reversing:

- The guard is unaffected. The rung governs *whether a person is asked*, never *what may run*, so
  the loop widens approval and not capability.
- The owner's answer to fork three was *inherit*. Adding `trust_rung` to `_SELF_RESTRAINT_KEYS`
  because of this row would be answering a question the owner already answered.
- `allow_bash` is still upstream of all of it and is per-turn and off by default.

*Measured 2026-09-27 (`P7-13`): the loop is narrower than recorded. Every rung with a looser one below
it asks before `manage_settings` in a clean chat, and every rung asks after untrusted content, so the
agent cannot lower its own rung unasked except through an allow rule the person saved for that call.*

**What would reopen this.** Any path by which Pantheon can change what the host agent will run —
a settings-sourced guard, a route that writes rules, an agent-reachable restart with different
arguments. At that point the boundary is gone and the denylist-only choice has to be re-put to the
owner, because it was made on the assumption the list holds.

---

## D-2026-09-13-01 — PKCE on the mailbox OAuth flow

**Decided 2026-09-13 by the owner**, answering `P18-06`:

> *"PKCE is needed. This is the exact defense against a MITM/DNS Poisoning attack and the like..
> If we release to the public and we aren't including PKCE - we open the users to an attack
> surface. our documentation now says we acknowledge that.. so we need to close this loop."*

**Decided:** the mailbox OAuth flow presents a `code_challenge` and redeems with a
`code_verifier`, for every provider whose record declares `supports_pkce`. The client stays
**confidential** — the client secret is still sent. PKCE is added *beside* it, not instead of it.

### Why the owner's reasoning is right, and where the textbook answer would have been wrong

The standard objection is that MITM is TLS's problem and PKCE addresses authorization-code
interception on the redirect leg. That objection assumes the redirect leg has TLS on it.

**In this product it frequently does not, by design.** `P18-04` made direct-access deployments
first class and went out of its way to keep them working: somebody reaching Pantheon at
`http://192.168.1.71:7000` is a supported configuration, and that row's own test
(`test_the_request_still_wins_over_the_default`) exists specifically to stop a proxy-shaped fix
breaking it. For those installs the redirect carrying `?code=…` is **plaintext on a LAN**. An
attacker who poisons DNS or sits in the path reads it. There is no TLS failing here; there is no
TLS.

What stops them redeeming that code today is the client secret. That is one credential, in one
`.env`, on a self-hosted box that the operator registered themselves — and a design which
concentrates the entire defence into a single secret is one leak away from having none.

The owner's second argument is the one that settles it independently of any of that: **the
documentation now says we know.** `P18-06` is written down, in a repository intended to go
public, stating that the flow has no PKCE and naming the reason it is not currently reachable. An
acknowledged weakness that ships unfixed is worse than an unknown one, because the acknowledgement
is the part an adversary reads first.

### What this does NOT do, stated so the record is not stronger than the fact

**PKCE does not make plaintext HTTP safe.** An attacker on that path can still take the session
cookie, and can still read the access and refresh tokens as they come back through the callback.
What PKCE removes is one specific ability: turning an intercepted authorization code into a
mailbox. It is defence in depth on the leg where this product's supported topology leaves a gap,
and calling it more than that would be the kind of claim `Law 9` exists to stop.

And one thing that cannot be proven from here: RFC 7636 §4.6 requires the authorization server to
**reject** an exchange whose verifier does not match. Both servers advertise or document support
(below), but whether each enforces it can only be established by a negative test against a live
provider with real credentials, which this tree cannot run. The protection is as good as their
enforcement, and that sentence is the honest ceiling on this entry.

### Support, taken from the servers rather than from prose

Checked because Google's own web-server documentation never mentions PKCE — it discusses it under
*native apps* — and an inference from prose would have been a guess about a security control.

| | source | says |
|---|---|---|
| Google | `accounts.google.com/.well-known/openid-configuration` | `"code_challenge_methods_supported": ["plain", "S256"]` — a property of the **authorization server**, against exactly the endpoints this flow posts to |
| Microsoft | the v2.0 authorization-code documentation | `code_challenge` / `code_challenge_method` *"recommended for all application types"*, required for SPAs |

**The two sources disagree in shape.** Microsoft's discovery document does **not** carry
`code_challenge_methods_supported` at all, while its prose documents the parameters; Google's
prose omits them for this client type while its discovery document advertises them. Neither is
wrong, and recording which source each answer came from is the only way a later reader can
re-check it.

`plain` is legal in RFC 7636 and is refused here: a `plain` challenge **is** the verifier, so an
interceptor who sees the authorize request already has both halves. `S256` only.

### The design, and the constraint that shaped it

The verifier has to outlive the redirect, and `make_oauth_state` is a signed envelope with **no
server-side record** — no store, no TTL, no cleanup job. The obvious move, putting the verifier
into that envelope, would have defeated PKCE completely: whoever catches the code catches the
state beside it, and a signed payload is readable by anyone holding it.

**So the verifier is encrypted into the state, and the state is still signed.** The interceptor
holds ciphertext they cannot open without the app key, so they cannot produce the verifier and
cannot redeem the code — the guarantee PKCE is supposed to give — while the flow stays stateless.
The signature still covers the ciphertext, because encryption alone would leave the account id and
owner forgeable, which is what the HMAC was there for. **Both, not either**, and
`tests/test_the_code_is_useless_without_the_verifier.py` pins exactly that: a mutation replacing
the encryption with the signing that was already there fails on an assertion that reads the
decoded state and looks for the verifier in it.

**Cost:** about fifteen lines across authorize and callback, one field in the state envelope, six
lines of primitives in `src/providers.py`. No new storage, no migration, no operator-visible
change. `supports_pkce` stops being a fact nobody reads and becomes the switch.

### What would reopen this

**The client becoming public** — one shipped client id, no secret, and no Cloud Console or Entra
registration before a person can link a mailbox. That is `P18`'s remaining `Law 15` friction and
it is the larger half of `P18-06`, deliberately left open: both providers **refuse** public
clients without PKCE, so this decision is its prerequisite rather than its alternative. It is a
question about whether the project owns a shared external identity that can be revoked — policy,
not engineering — and it stays the owner's.

---

## D-2026-09-12-01 — four answers: one record shape, take the backport, cherry-pick the fixes, leave the rung

Four questions had been sitting open across `P18`, `P19` and `D-2026-09-11-01`. The owner answered
all four on 2026-09-12, and one of them corrected the row it was answering.

### `P18-05` is broader than it was filed — **both shapes, one record**

The row was written about **mailbox** providers, with Microsoft as the named gap. The owner's list
— *"Google, GitHub, Slack, etc… Possibly even Anthropic/Claude with OpenAI/Codex/ChatGPT"* — is
mostly **not mailboxes**. That is not a misunderstanding to correct; it is the row being too narrow.

**So the abstraction serves both, and the row was already pointing at it.** `P18-05` says *"the row
is the abstraction, not the list"* and names `INTEGRATION_PRESETS` (`src/integrations.py:29`) as the
obvious home — a table whose `auth_type` is only `header` or `none`, with no client id, no scope and
no endpoints. That is exactly the shape that cannot express *sign in with GitHub* **or** *sign in
with Microsoft*. One record type — endpoints, scopes, whether a client secret is needed, what a
successful link fills in — serves a mailbox and a service equally, because the difference between
them is which fields a provider populates, not which flow it runs.

**Microsoft stays the proof** because it is the case with the most constraints: it needs a mailbox's
IMAP/SMTP transport *and* OAuth, so a record that satisfies it satisfies the simpler ones. Adding
GitHub after that is data.

### `B70` — take the backport now, despite the exposure being low

The owner: *"Security risks aren't exactly too much of a concern - there **is** no external
connection (yet - I may tailscale this out one day just for my own trusted devices though)."*

That is a correct read of today's risk and it is **why the backport is cheap rather than why it is
unnecessary**. The choice was taken on the parenthesis: a control added now costs one session and a
control added the week the box goes onto a tailnet costs a decision made under pressure, by somebody
who has to remember it exists. The patch **adds** controls and changes nothing for a browser
session, so there is no behaviour to regret.

**It also stops being only about exposure once the two halves are separated.** The API-token half
matters when something else holds a credential. The forged-grant half is a **confused deputy on an
ordinary authenticated route** — the server read an approval grant back out of message metadata that
a caller could write — and *"no external connection"* does not help there, because the caller is
already inside. That half would have been worth taking even on the *defer* answer.

### `P19-06` — cherry-pick the five fixes, leave the rest

Not a full merge. The five are real (`#6158` docker cache parent ownership, `#6228` caching a
successful-but-empty Tailscale lookup, `#6174` task singleflight cleanup on cancellation, `#5937`
psycopg2-binary, `#6168` version alignment); the rest are documentation restructuring and dependency
bumps. **The conflicts vanish rather than being resolved**: all 18 were in files these five never
touch — the branding assets this fork renamed, `README.md`, `specs/`, `website/`. A merge would have
forced a judgement on every one of them in order to collect five fixes.

`#6228` is the one worth naming: a Tailscale lookup that succeeds and returns nothing was not being
cached, so the empty answer was re-fetched every time. That is `P15`'s subject exactly, arriving
from upstream.

### `trust_rung` stays writable — the loop is accepted, again and deliberately

`D-2026-09-11-01` recorded it as knowingly accepted and asked. The answer is to leave it, and it is
consistent with `D-2026-09-08-04`: *"full automation only works if the LLM in agent mode can define
its own parameters (with failsafes and safeguards)."* A rung the agent cannot move is a parameter it
cannot define.

**What keeps this defensible is the split that decision already made.** The rung governs *whether a
person is asked*; `netagent/guard.py`'s 52 rules govern *what may run*, live in another process, and
have no writer. So the loop widens approval and never capability — and `allow_bash` remains upstream
of all of it, per-turn and off by default.

**What would reopen it.** Any path by which the rung starts gating capability rather than approval.
The moment a rung decides *what* rather than *who is asked*, the agent writing its own is a
different question and this answer does not cover it.

---

## D-2026-09-14-01 — the `memory` server stops being spawned, and keeps working

`B67` set its own bar: *"either `manage_memory` routes to the server or the server stops being
connected, and the reason is written down."* This is the reason.

**It stops being connected.** `src/builtin_mcp.py` goes from four built-in servers to three.

### Why the answer is not `B66`'s answer

`B66` was the same shape and got the opposite verdict, so the difference is the whole argument.
There, `manage_rag` was *named twice in the system prompt* as the place to offload a large tool
result, the in-process form was a **third, smaller implementation** missing the action the prompt
asked for, and routing to the server gave the agent the capability the prompt already promised.

Here the two forms are the same size. Both expose `list`, `add`, `edit`, `delete`, `search`; both
take `action`, `text`, `memory_id`, `category`; the prose descriptions differ in wording and in
nothing else. So routing gains no capability — and it **costs** one.

`src/app_initializer.py:65` builds a `MemoryVectorStore` in the main process and holds it for the
process lifetime; retrieval reads that object during a turn. A write that went to the subprocess
would update the subprocess's index, and this process's index would not learn about it until a
reload. Memory added mid-conversation would be invisible to the retrieval that is the point of
having it. **Routing would have converted dead weight into a stale read** — the strictly worse of
the two ways to be wrong, because dead weight is measurable and a stale index is not.

### What was actually being paid for

`_ensure_init` builds `MemoryManager` *and* a `MemoryVectorStore` on the first call — and the first
call never came, so in the ordinary case the subprocess sat at idle holding an import of
`src.memory` and nothing else. The cost is a spawned Python process per startup, its imports, and a
connection slot in `McpManager`. Small, and paid every single start, for a name no code path could
produce: `manage_memory` is in `TOOL_TAGS` and dispatches through `dispatch_ai_tool`; there is no
`_MCP_TOOL_MAP` entry and no `mcp__*` name in any tag set, so `mcp__memory__manage_memory` was
unreachable by construction rather than by accident.

`P17-08`'s run on the owner's deployment agrees from the other side: **offered 22 times, called 0.**
That figure is corroboration and not the argument — the argument is readable in the dispatch chain,
which matters because a zero can also mean *"nobody wanted it"* and here it means *"nobody could."*

### `D-2026-09-10-03` predicted this, and the prediction is the point

That decision's rule — *a capability is an MCP server when it must run in its own process* — was
tested against the four servers and scored 3 of 4, with `memory` the miss it explicitly named as a
**placement** error rather than a behaviour one. It is now not a miss. The rule has since predicted
one defect and mispredicted none, which is a thin record but a real one.

**`image_gen` is the remaining miss and is deliberately left alone.** The rule says native: 185
lines, no state of its own, one `httpx` call and a file write. But `generate_image` **is reachable**
— it has an `_MCP_TOOL_MAP` entry — so disconnecting it removes a working capability, which `Law 1`
forbids, and folding it into the native path is a rewrite of a thing that works. It is a tidiness
row and it is not this row. The distinction that decides both: **`memory` was disconnected because
nothing could call it, not because the rule disliked where it sat.**

### The file stays, and stays supported

`Law 1` is *we add, never subtract*, and nothing a person can reach today stops working:
`mcp_servers/memory_server.py` was never reachable through Pantheon, and remains a working
standalone MCP server for any client pointed at it. Its module docstring now says so, says Pantheon
no longer spawns it, and says what `PANTHEON_MCP_MEMORY_OWNER` is for — because a server that used
to be started for you and now is not needs to tell the next reader how to start it.

### The list of built-in servers was in two places, and removing one entry proved it

Taking `memory` out of `_BUILTIN_SERVERS` left `McpManager.is_builtin` — a **literal set** thirty
lines long in another module — still answering `True` for it. Two spellings of one list, found by
changing one of them.

**Saying `True` there mutes a server.** Built-in Python servers are skipped from
`get_all_openai_schemas` and from `get_tool_descriptions_for_prompt`, which is the mechanism that
made `mcp__memory__manage_memory` unreachable in the first place. So an operator registering *their
own* server under the id `memory` — and that is the id the canonical upstream memory server uses, so
it is a likely collision rather than a contrived one — would have had its tools dropped from both
call channels with no error in either. That is `B66`'s failure mode, arriving through a stale
literal instead of a missing tag.

`is_builtin` now reads `_BUILTIN_SERVERS`. The `builtin_` prefix test stays for the NPX servers,
whose ids all carry it. No checker was added: a derived value has nothing to compare against, and a
rule that exists twice is what `Law 14` is about.

### What would reopen this

The Brain's live write path moving out of the main process. If `MemoryVectorStore` stops being an
object `app_initializer` holds, the stale-index cost disappears and routing becomes a free choice
again rather than a regression.

---

## D-2026-09-14-02 — the schema register is the source, and the servers derive

`B74` asked for *"one schema per tool name, derived rather than retyped."* Two things had to be
decided to land that: **which copy wins**, and **what to do with what the losing copy said**.

### Which copy wins, and why there was no choice

`src/tool_schemas.py`. The direction is forced rather than preferred: `mcp_servers/*` already import
from `src/` and nothing imports the other way, so making the servers authoritative would drag
`mcp.types` into the core schema register — a runtime dependency on the MCP SDK in the module that
every tool channel reads, in exchange for nothing.

`mcp_tool_schema(name)` returns `{"name", "description", "inputSchema"}` — `mcp.types.Tool`'s keyword
arguments — deep-copied, so a server that edits what it gets back cannot reach into the register
everything else reads. A name with no function schema raises `KeyError` instead of inventing an
empty one, because the two reasons a name is missing look identical from inside that function: it
is either a fenced-channel tool that correctly has no schema (`download_attachment`, `search_emails`,
`generate_image`), or a registration somebody missed. Telling those apart is a question about the
whole surface, so `.pantheon/check-mcp-schemas.py` answers it and the helper refuses.

### What the losing copy said, which is the part that mattered

The servers' schemas were **not** simply a stale echo. Merging them into the register added three
parameters and relaxed one false constraint, all of which the handlers already honoured:

| tool | the register gained | already true in the handler |
|---|---|---|
| `send_email` | `cc`, `bcc` | `_send_email(cc=…, bcc=…)` |
| `reply_to_email` | `reply_all` | `_reply_to_email(reply_all=…)` |
| `read_email` | `message_id`; `uid` stops being required | `_read_email` takes either and errors with neither |

**So the agent could not cc anybody.** The capability worked, the server declared it, and both
registers the model reads — `FUNCTION_TOOL_SCHEMAS` and the system prompt's `send_email` block —
named neither `cc` nor `bcc`. That is `B66`'s shape exactly, arriving through a schema written twice
instead of a tag left out, and it is why this row was worth more than its tidiness framing. The
prompt was fixed alongside the schema, because for email the prompt **is** the live register: bare
email fences route to the MCP server through `BUILTIN_EMAIL_TOOLS`, and built-in Python servers are
skipped from the function schemas, so a parameter added to the schema alone would still have been
unreachable.

Twenty-one machine-readable `default` values were carried over the same way. They existed only on
the server side and only in prose here — `"IMAP folder (default: INBOX)"` is a sentence, `"default":
"INBOX"` is something a client can use.

**Nothing was lost, and that is measured rather than asserted.** The served schemas were captured
from `git archive HEAD` before the change and compared against the new ones: 19 tools served before
and after, **no property dropped, no default dropped, no `required` field tightened**, one property
gained (`list_emails.limit`, which the handler already honoured and the server's schema had never
mentioned). On the register side: 73 function schemas, same names, nothing lost, three parameters
gained. `Law 1` holds on a diff, not on a claim.

### Why a checker and not a convention

The same reason as every other checker here. The equality could be restored by hand today and drift
again tomorrow, so the checker asserts **derivation** as well as equality — a hand-written schema
that happens to match is a finding, because matching by coincidence is the state this row started
in. Schemas are compared by **calling** `list_tools()` rather than by reading the file, because
`email_server` builds its schemas at runtime and a server that builds a schema is still serving one
(`Law 20`).

### What is deliberately not decided here

**The five email tools with no function schema stay as they are.** `download_attachment`,
`draft_email`, `draft_email_reply`, `ai_draft_email_reply` and `search_emails` are in `TOOL_TAGS` and
in `BUILTIN_EMAIL_TOOLS`, so the fenced channel reaches them and the fenced channel carries no
schema. Giving them function schemas would open the function-call channel for them, which is a
change in behaviour and not a tidying — `P17-12` is where that belongs.

**What would reopen this.** A server that needs to serve a schema Pantheon should not offer, or
offer one a server should not serve. There is no such case today; the moment there is, the helper
needs a way to say so and this decision needs revisiting rather than an exemption table.

---

## D-2026-09-14-03 — the themes are not repainted, because they are the user's to repaint

**The owner's ruling, verbatim:** *"We don't have to touch themes unless its absolutely critical.
They're all customizable (look at how themes work as a whole)."*

This settles `B15`, `B16`, `B22` and `B23`, which had been queued behind a contrast decision.

### What it settles

`B15` measured every one of the sixteen palettes and found two — `cute` at **3.44:1** and
`retrowave` at **4.15:1** — putting body text under WCAG AA against their own panel. Re-measured
2026-09-14: unchanged to two decimal places. `B22` found nineteen semantic tokens as static `:root`
literals, several unreadable on the light palettes (`--green` on `paper` is **1.37:1**). `B23` found
five link idioms where the row claimed two.

All of that stands as measurement and none of it gets repainted. The reason is the shape of the
feature: **a theme here is data a person edits**, not a constant the program ships. Sixteen presets,
fourteen advanced keys each, an editor, an export/import round trip, and a `create_theme` tool. A
default that reads badly is a default somebody changes in thirty seconds.

**`B16` also carried a false headline, and it is withdrawn rather than acted on.** It says the
accent *"falls below the 3:1 graphic floor on three light themes"* and then quotes `light` at
**3.03** — above 3.0. Against `--panel` exactly two fail (`paper` 2.24, `cute` 2.56); the third is
true only against `--bg`. The row conflated two surfaces.

### What it does not settle, and the distinction matters

**`B21` is not a theme row.** It is the customiser being broken, and the owner's argument is what
makes it load-bearing: *they're all customizable* has to be true for a bad default to be acceptable.
It is not, quite. The advanced-key list exists in **eleven** places, and the four `src/` copies have
drifted from the seven front-end ones in both directions:

  * `create_theme` accepts `accentPrimary`, `accentError`, `sectionAccent` and `toggleBg` — **four
    keys no writer writes**. They validate, they persist into the user's stored theme, they survive
    export and import, and `ai_interaction.py` reports *"with N advanced overrides"* counting them.
    The agent asserts an effect that never happened.
  * `brandMixTo` and `hamburgerColor` are **real editor keys the tool does not accept**, and the
    parse loop has no final `else` — so asking for one is dropped with no error and no message.

So the two failures are *lying about a change that did not land* and *silently discarding one that
should have*. Both are about whether a person can actually repaint a theme, which is the premise of
this decision. `B21` stays open and stays worked.

### What would reopen the rest

A palette shipping as the default that a person cannot see, or an accessibility commitment made to
somebody outside this repo. Neither is true today: the default is `dark` at 12.72:1, and the two
under-floor palettes are opt-in by name.

---

## D-2026-09-14-04 — `PRECACHE` is the shell's transitive closure, and install derives it

`B57` asked the question before it asked for a fix: *is `PRECACHE` meant to be the shell's
transitive closure at all, or is the opportunistic `cache.put` the design and the list should say
so?* It is the closure, install derives it, and the runtime path keeps the job it is actually good
at.

### The measurement the decision rests on

Walking the imports out of the 32 `<script type="module">` tags in `static/index.html` reaches
**172 modules**. `PRECACHE` and `PANEL_PRECACHE` together named **105** of them; **67** were named
by no entry under any URL, including `toolWindowZOrder.js` (27 importers), `escMenuStack.js` (18),
`windowDrag.js` (12) and `modalManager.js` (11). Measured twice, from opposite ends — a Python walk
from index.html's tags and the worker's own JS walk from the precache seeds — and the two sets are
identical, which is the only reason the number is quotable.

### Why it cannot be the opportunistic path

The tempting answer is that the fetch handler already does this: `/static/*.js` is network-first
with a `cache.put` on every OK response, so one online visit fills the graph in. That is true and it
is why nothing noticed for 415 `CACHE_NAME` bumps. It is still the wrong answer, for three reasons
that are all mechanism rather than preference:

  * **`activate` deletes what the fetch handler wrote.** It drops every cache whose key is not the
    current `CACHE_NAME`, so a bump discards the whole opportunistic population. The bump is not a
    rare event: 415 of them, **13 in the week this was found** — the policy is to bump whenever the
    list or the worker logic changes. A store that is emptied by the same event that refreshes it
    is not a guarantee; it is a cache.
  * **On the visit that matters most it contributes nothing.** `index.html:3272` registers the
    worker from the bottom of the document, after the page has already fetched its own module
    graph. Those fetches are uncontrolled — `clients.claim()` arrives long after them — so a cold
    install caches exactly the two lists and nothing else.
  * **An ES module graph loads whole or not at all.** This is what makes the gap qualitative. A root
    whose imports are missing does not degrade, it does not run. With 67 modules absent, **21 of the
    32 roots could not complete**, `app.js` and `chat.js` among them. Offline from a fresh install
    the shell painted — `/` and `style.css` are precached — and nothing ran. "Some features missing"
    would have been a defensible design point. "Nothing runs" is not one.

So the two lists were never a smaller version of the right list. As an offline guarantee they were
worth the 11 leaf roots that import nothing.

### Why the list is derived rather than lengthened

Adding 67 lines would have fixed these 67 and left the 68th to be found by hand, which is how
`P3-11`, `B54`, `B58` and this row all arrived — four rows, one defect class, each a fresh batch of
URLs somebody had to notice. `Law 13`: the closure is one fact and it is already written down, in
the imports themselves.

There is **no build step in this repo** — `package.json` has no `scripts` block and nothing
generates `static/`. That rules out the usual answer (generate the manifest at build time) and
leaves two:

  * a checked-in generator plus a test asserting the file is up to date. Rejected: it still depends
    on a human remembering to run it, and `D-2026-09-14-01` has already ruled against holding a
    derived value next to the thing it was derived from.
  * **derive at install time, in the worker.** Taken. `precacheShellGraph` reads each module it
    fetches — it has the body in hand, it is about to store it — follows the import specifiers, and
    walks breadth-first until nothing new appears. Three rounds on this tree.

The lists stay, and their job changes from *manifest* to *seed*. That is not a hedge: the seeds are
exactly what a walk cannot derive — the HTML shell, the stylesheet, the fonts and vendored libs
nothing imports, and any module reached through a computed specifier, of which `login.html`'s
`import(f('/static/js/theme.js'))` is the one in this tree. `Law 1` holds literally: every entry
that was precached before is still precached, and a test asserts it rather than assuming it.

**`PANEL_PRECACHE` is now derived too, and is deliberately kept.** Seeding the walk from `PRECACHE`
alone builds a byte-identical cache, because `js/panels.js` is in the shell graph and
`import('./galleryEditor.js')` is a specifier like any other. Removing the list would be a
behaviour-neutral tidy that deletes the sentence explaining why a lazily-loaded panel belongs in an
offline manifest, and would silently become wrong the day `panels.js` leaves the critical path. It
stays as the declaration of intent and as the floor.

### What it costs, stated rather than buried

Install now fetches **172 modules (6.7 MB) instead of 105 (4.6 MB)** — about **+2 MB per install**,
paid on a cold install and on every `CACHE_NAME` bump, with `cache: 'reload'` forcing a full 200 on
each. That is the same currency in which mermaid was refused a precache slot, and the trade is
different for a reason worth writing down: mermaid's 3.5 MB are bytes most sessions never need,
while these 2 MB are the shell's own static imports, which every cold load downloads anyway. The
duplicate is the install's, not the user's. `/static/lib/` stays outside the walk so mermaid's
refusal survives the change.

### What would reopen this

A build step arriving, which would make generate-and-check cheaper than a runtime walk. Or the
install cost mattering: `app.py`'s `_RevalidatingStatic` stamps `Cache-Control: no-cache` on every
`.js`, so an install that dropped `cache: 'reload'` would revalidate into 304s instead of refetching
6.7 MB. That is a real saving and a separate question — it changes what install does for the 105
URLs that were already there, not just the 67 this row added.

---

## D-2026-09-15-01 — a boolean setting gets a third value, so *no* can be said

`B90` asked whether an operator can turn three switches off and have them stay off. They could
not, and the reason was the storage shape rather than any caller: `metrics_enabled`,
`searxng_widen_engines` and `allow_model_download` each resolved as
`bool(get_setting(K, False)) or <env truthy>`, and an `or` is one-way.

### The measurement the decision rests on

Driven 2026-09-15 against a fresh `PANTHEON_DATA_DIR`, through the three real resolvers rather
than by reading them. With all three **stored `False`** and `PANTHEON_METRICS_ENABLED=1`,
`SEARXNG_WIDEN_ENGINES=1`, `PANTHEON_ALLOW_MODEL_DOWNLOAD=1`: **effective `True`, `True`,
`True`.** The operator's explicit *off* was not overridden loudly — it was never read.

Two further facts shaped the fix. **All three ship in every `docker-compose*.yml`** as
`${VAR:-0}`, so every Docker install carries the variables; the scenario is an operator who set
one to `1` once to fetch a model and later turned the switch off in settings. And **none of the
three has a field in the settings UI** — grepped across `static/` and the templates, zero hits —
so the only way to write one is `POST /api/auth/settings`, which writes the whole merged dict.

### Why `setting_is_explicit` is the wrong tool, and that is not a defect in it

It answers presence AND a non-default value. The stored `False` **was** the shipped default, so
it correctly answered `False`, and its own docstring names this cost. No change at any of the
three call sites could have recovered the distinction, because the distinction was not in the
data. This is what makes `B90` a storage row rather than a caller row.

### Decided: the shipped default becomes `None`, and a stored bool outranks the environment

`DEFAULT_SETTINGS` now ships `None` for the three keys. `None` means *nobody has chosen*; `True`
and `False` are both choices. `src/settings.env_backed_flag` resolves **stored choice → environment
→ default**, which is the order `env_backed` already implements for strings and the order
`resolve_task_concurrency_cap` documents — these three were the only pairs in the tree where the
environment sat *above* the stored value, and they got there through the `or` rather than through
a decision.

`bool(None)` is `False`, so every consumer reading these keys with `bool()` is unchanged, and the
shipped behaviour is still off — which `Law 16` requires of `allow_model_download` and which three
existing tests now assert as a property rather than as a byte.

### The alternatives, and why each was rejected

* **Record explicitness alongside the value.** A second store of a fact the value can hold itself.
  `Law 13`: the tri-state *is* the explicitness, and a parallel ledger drifts from the thing it
  describes.
* **A sentinel string in `settings.json`.** Every JSON consumer would have to learn it, and
  `bool("__unset__")` is `True` — the `bool("false")` trap `B20` names, rebuilt deliberately.
* **Invert precedence for these three keys.** Cheapest to write and impossible to explain: an
  operator would have three keys where settings beat the environment and 24 where it does not,
  with nothing saying which is which. It also does not fix the row — it moves the operator who
  loses from one side to the other.
* **A UI field.** Necessary eventually and not sufficient now: a toggle writing `false` into a
  store that cannot tell `false` from the default changes nothing. Filed as `B95`.
* **`public_origin.source_of` — let the environment keep winning and say so.** `B90` names this
  as the cheap option and it is genuinely cheaper. Rejected as the *whole* answer because
  `allow_model_download` is the `Law 16` gate: an interface that explains why Pantheon is
  fetching a model from HuggingFace against the operator's written *no* is a better error
  message, not a fix. **Kept as the other half** — `env_backed_flag` logs once, at WARNING, naming
  the variable and the key, whenever a stored `False` is the reason the environment lost.

### What it costs, stated rather than buried

**One class of install changes behaviour at upgrade**, and only one: an install that already
carries a materialised `False` on disk — written by a pre-2026-09-15 admin save — **and** a truthy
variable for the same key. There the environment won yesterday and the stored value wins today.
All three fail closed: `/metrics` starts answering 404, a failed search stops widening to Google,
and a model stops being fetched. For two of the three that is the `Law 16` direction; for
`metrics_enabled` it is a Prometheus scrape that breaks, and that is the real cost.

It is not silent. The warning fires on exactly that pair and on nothing else, names both layers,
and says which line of `data/settings.json` to delete to hand the decision back to the
environment. A migration was weighed and rejected: `data/settings.json` carries no schema version,
and a materialised `False` is byte-identical to a chosen one, so a rewrite would have had to guess
at intent in precisely the case where intent is the question.

Every *other* install is unaffected, including the common one. A materialising save now writes
`null` rather than `False`, so opening the settings panel no longer manufactures a choice — which
is `Law 1` held where `B20` found it broken.

### What would reopen this

A settings store that records when and by whom each key was written, which would make the
tri-state unnecessary and the migration decidable. Or a fourth key needing the same treatment
without a UI field — the shape generalises, but three keys is not yet a pattern, and
`.pantheon/check-env-declared.py` now fails the build if a tri-state key is read back through
`get_setting`, so a fourth cannot arrive quietly.

---

## D-2026-09-15-02 — one vocabulary for environment switches, and nine sites that keep their own

`B91` counted the spellings of "is this environment variable true". Re-measured 2026-09-15 by AST
across every tracked `.py` outside `tests/` and `.pantheon/`: **38 environment booleans judged by
10 incompatible rules.** `PANTHEON_STARTUP_WARMUPS=1` was on and `IMAP_STARTTLS=1` was off in one
process. `AUTH_ENABLED=0` left authentication **enabled**. `CLEANUP_ENABLED=" true"` was off, at
the one site of the 38 that never called `.strip()`.

### Decided: the vocabulary is the union of what the tree already accepted

    ON   1  true  yes  on          OFF  0  false  no  off

Case-folded, whitespace-stripped, and **nothing admitted that no site accepted before**. `y` and
`n` were considered and refused: no site in this tree accepted `y` on an environment variable, so
admitting it would widen 38 sites on a preference, and admitting `n` is worse — the six
`not in (...)` sites read an unrecognised word as ON, so `n` would silently turn six switches off.
The asymmetry with `yes` is the price and it is the smaller one.

`env_truthy` returns **three** values. Blank, whitespace and an unrecognised word all answer
`None`, and the caller's own default decides. That is not a new rule: `settings.env_backed` already
settled *blank means unset* for the string half of this question and says so in its docstring
(`Law 14`). It is also what makes adoption nearly behaviour-preserving — a site spelled
`== "true"` is *off unless true*, a site spelled `not in ("0","false","no")` is *on unless one of
these*, and passing that site's own default reproduces its answer for every value it already knew.

The module is `src/env_flags.py` and imports nothing but `os`, because `src/runtime_limits` is one
of its callers and is imported lazily from `src/tool_utils`, which forbids project imports to
avoid a cycle. `tests/test_tool_utils_import_clean.py` enforces that closure transitively, so the
exemption is measured rather than asserted.

### Why nine sites keep their own rule

`Law 1`. Unifying a spelling changes meaning for an operator who already typed a value, and at
nine sites the direction of that change is a loosened control or a live deployment flipping:

| site | today | under the shared rule | why it is held |
|---|---|---|---|
| `AUTH_ENABLED` | `=0` leaves auth **on** | `=0` disables auth | a host boots unauthenticated after an upgrade |
| `LOCALHOST_BYPASS` ×2 | `=1` does nothing | `=1` bypasses auth on loopback | `FORBIDDEN.md` Part 2; both sites move together or not at all |
| `PANTHEON_SINGLE_USER` | `=false` stays single-user | `=false` rejects unauthenticated requests | correct, and an outage for whoever relies on the fallback owner |
| `SECURE_COOKIES` | `=1` auto-detects the scheme | `=1` means true | a Secure cookie over plain HTTP locks the operator out |
| `PANTHEON_NETAGENT_ALLOW_EXEC` | `=on` does nothing | `=on` permits remote command execution | its own docs promise "a deliberate act" |
| `PANTHEON_ALLOW_PRIVATE_CALDAV` | `=on` does nothing | `=on` disables an SSRF guard | a guard should not widen by sweep |
| `PANTHEON_BROWSER_ISOLATED` | `=off` keeps `--isolated` | `=off` drops it | the mirror image of its neighbour: widening loosens here and tightens there |
| `DEMO_ALLOW_WIPE` | only `=1` | four spellings | an irreversible expunge |

The exemption is a `# env-spelling: <reason>` comment **at the site**, not a list inside the
checker — the same reasoning that makes each `NOT_OURS` entry say whose variable it is. A list of
names in a checker is a list nobody reads next to the code it is about.

### What it costs

**22 sites changed meaning, all in one direction each, and all enumerated in `B91`.** Eleven SSRF
switches and four mail TLS flags now turn ON for `1`/`yes`/`on` where they silently did nothing —
a tightening in every case. `CLEANUP_ENABLED` gained a `.strip()`. Three sites read a bare `X=`
as *unset* where they read it as *off*. Nothing moved in the permissive direction.

### What would reopen this

A held site becoming safe to unify — most likely `SECURE_COOKIES`, whose `=1` meaning
*auto-detect* is indefensible and needs only a release note. Or a genuine need for `y`/`n`, which
should arrive as a request from an operator rather than as a tidy.

---

## D-2026-09-16-01 — `basicsr` 1.4.2 ships with a published advisory, and that is a decision

*Rows `B320`, `B322`, `B323`. Written the day the dependency audit was made blocking, because a
gate that blocks needs an honest answer for the first finding it cannot fix.*

**Decided:** Pantheon ships `basicsr` 1.4.2 with **PYSEC-2026-1215 / CVE-2024-27763** open against
it, as a recorded accepted risk with an expiry, rather than suppressing it quietly or dropping the
feature that depends on it.

### What was measured

`pip-audit` run inside the running production image flags exactly one package. `basicsr`
1.4.2's `basicsr/utils/dist_util.py` builds a shell command by interpolation:

```python
subprocess.getoutput(f'scontrol show hostname {node_list} | head -n1')
```

`node_list` comes from the `SLURM_NODELIST` environment variable, unquoted and unvalidated, and
`subprocess.getoutput` runs the string through a shell. A node list containing shell
metacharacters therefore executes as a command.

### Why it does not apply here

That line sits in `_init_dist_slurm`, reachable only via `init_dist(launcher='slurm')` —
basicsr's distributed **training** entry point. Pantheon installs basicsr only as a transitive
dependency of Real-ESRGAN, and uses it only for upscaling **inference**. No Pantheon code path
calls `init_dist`; Real-ESRGAN's inference path does not either. Reaching the bug additionally
requires setting an environment variable on the process, and anybody who can do that already has
local code execution — a strictly larger capability than the one the bug grants.

### Why there is no fix to take

**1.4.2 is the latest release of basicsr.** It was published 2022-08-30 and the project has had no
release in four years. `realesrgan` requires `basicsr>=1.4.2`, so no version exists that satisfies
the dependency and is not flagged. "Upgrade" is not an option that was declined; it is an option
that does not exist. `pip-audit` reports the advisory with no fix version for that reason.

### Why this is written down rather than added to an ignore list

An unexplained entry on an ignore list is the defect class this project keeps finding. It fails
in one of two ways, both observed elsewhere in this tree: the next person deletes the entry
because nothing says why it is there, or they stop reading the tool's output because part of it
is noise they have been told to skip.

Two suppressions of this finding now point here:

* `.pantheon/dependency-advisories.toml` carries the full reasoning and is what
  `.pantheon/audit-dependencies.py` consults before failing a build. The audit **prints the
  reasoning next to the findings that did fail**, so it lands in a log somebody is already
  reading rather than in a file they would have to know to open.
* `.github/workflows/container-trivy.yml` passes `ignore-unfixed: true`, which has been silently
  dropping exactly this finding since the job was written — an unexplained suppression that
  predates this decision and had no reasoning anywhere. The flag stays (a fixless CVE in an
  upstream OS package must not block a merge on an advisory scan), and now says why.

### What it costs

An operator who installs the Real-ESRGAN upscaler gets a package with a published advisory in
their environment, and any scanner they run will say so. That is a real cost and the register
records it rather than hiding it. The alternative — dropping Real-ESRGAN — removes a working
feature to make a report cleaner, which `Law 1` forbids and which would not make anybody safer.

### What would reopen this

Any of the following makes this entry wrong, and `.pantheon/check-pins.py` fails the gate on the
first two by construction:

* basicsr publishes a release after 1.4.2 — pin to it and delete the register entry.
* Pantheon, Real-ESRGAN, or a future dependency calls `basicsr.utils.dist_util.init_dist` on any
  path, including a training or fine-tuning feature. The code path is then live and this reasoning
  is void.
* Real-ESRGAN is replaced by an upscaler that does not pull basicsr in — the entry is then stale.
* A second, unrelated advisory is published against basicsr. The register accepts exactly one
  advisory by id; a new id is a new decision.

### Who looks again, and when

`review_by = 2027-03-16`, six months out, and the offline checker **fails the release gate** once
that date passes. The remedy for that red gate is to re-read the advisory and record what is true
then. Moving the date without looking is the failure this entry exists to prevent.

---

## D-2026-09-18-01 — the events table stays in SQLite, and a hosted metrics store is not on the table

*Row `P14-06`. Written the day the row was picked up, because the two rows it gates — `P14-07`'s
bounding and `P14-08`'s judge — were both waiting on which store this phase is built on.*

**Decided:** `P14-01`'s `events` table stays in the application's own SQLite database. No
TimescaleDB, no second server process, and — separately and permanently — **no hosted metrics
backend unless the operator links one themselves**. `DEFERRED.md` D-05's case for Timescale is
not refused on taste; it is refused on the numbers below, and it keeps its revisit condition.

### What was measured

Rows generated against the shipped schema (three indexes, `llm_round` / `tool_call` / `retrieval`
/ `approval` in the ratios `P14-02` writes), then read back through `usage_over_time()` and
`usage_summary()` exactly as the Settings panel calls them:

| Shape | Rows | File | `usage_over_time(30)` | `usage_summary(90)` |
|---|---|---|---|---|
| 90 days × 200 events/day — an ordinary single-user install | 18,000 | 11 MB | 13 ms | 18 ms |
| 90 days × 2,000 events/day — a heavy one | 180,000 | 88 MB | 87 ms | 214 ms |
| 365 days × 2,000 events/day — retention off, a year in | 730,000 | 369 MB | 195 ms | 297 ms |

**A year of a heavy install draws its chart in under a fifth of a second.** That is the whole
argument. Hypertables, native compression and continuous aggregates are answers to a problem this
table does not have and will not have at the volume one person's harness produces.

### What it costs to say no

* **No compression.** 506 bytes a row on disk, and the 90-day default window is the ceiling that
  makes that irrelevant. An operator who turns retention off is choosing ~185 MB a year at heavy
  use, and is now told so — see below.
* **No continuous aggregates.** The daily rollup is recomputed per request. Measured at 195 ms
  over 730,000 rows, and the panel queries only when it is opened (`P14-05`), so the cost lands on
  someone who asked for it.
* **No horizontal anything.** Correct: `D-2026-09-01-01` says who this is for. One box.

### The clause that is not a performance question

`Law 16` clause 4, and the owner's amendment: *"telemetry is fine, but 'phone home' to an external
destination is not allowed."* A hosted metrics backend — Grafana Cloud, Datadog, anything with an
ingest key — is that, whatever the vendor's word for it is, and it does not become acceptable by
being convenient. The two shapes that are allowed already shipped and are both operator-addressed:
`P16-12`'s `/metrics` scrape (pull — nothing leaves unless something on the operator's own network
asks) and `P16-19`'s OTLP push to an endpoint that ships **empty** (`D-2026-09-05-01`). This
decision adds nothing to that surface and forecloses the third shape.

### What the code does about it, so this is not just a paragraph

A decision that SQLite is *fine until it is not* is dishonest unless somebody can tell which side
of "not" they are on, and until this row nothing in the product could say how many rows that table
held.

* `src/events.py: store_status()` reports rows, span, estimated size and `pressure` against two
  named thresholds — `STORE_WATCH_ROWS = 500,000` (~250 MB, ~130 ms a chart) and
  `STORE_OVER_ROWS = 2,000,000` (~1 GB, a chart a person waits for).
* `src/self_checks.py: events_store_size()` puts that in front of the operator on the surface
  `P16-15` built for exactly this, with the remedy on the row. It is also the first thing that
  says anything at all about `events_retention_days = 0` — *keep everything* is a real choice and
  it should not be a silent one.
* **The measurement faulted one thing and it is fixed rather than filed:** the retention prune ran
  as a single `DELETE`, on the thread that has just finished somebody's chat turn, and 550,000
  expired rows took **7.3 seconds**. It is batched and time-boxed now (5,000 rows a pass, 0.5 s a
  turn), and an unfinished prune rearms the 24-hour gate so the backlog drains over a few turns
  instead of stalling one. Steady state — a day's expiry, a couple of thousand rows — finishes in
  the first batch and is unchanged.

### What reopens it

* `store_status()` reports `over` on a real install. That is the revisit condition, and it is now
  a reading rather than a memory.
* Postgres arrives for a different reason. `D-04` is explicit that the swap which actually pays is
  Postgres replacing SQLite **and** Chroma at once; if that happens, Timescale is an extension on a
  database that is already there rather than a second server, and the arithmetic changes.
* Retention is genuinely needed in years rather than days — a compliance requirement, a research
  archive. Compression is the honest answer to that and this table is not it.

**What does not reopen it:** a hosted backend being easier. That is the clause, not the trade-off.

---

## D-2026-09-18-02 — the eval harness does not get a judge model, and every score says so

*Row `P14-08`, which asked for a judge **"if it earns its place"**. It does not, and this records
the measurement rather than the preference — the next agent to read `P14-03` will want to add one.*

**Decided:** `src/evals.py` grades deterministically and has no model-graded scoring. A suite that
configures one is **refused**, by name, pointing here. Every result carries `grading:
"deterministic"`, so if this is ever reversed the method travels with the number instead of
changing underneath it.

### What was measured

* **The deterministic scorer, as it ships.** 10,000 scorings of one case through `score_case`:
  **one** distinct verdict, 66 ms total, 6.6 µs each, **zero model calls**. That is the baseline a
  judge has to beat, and what it would be replacing is not "vibes" — it is a free, reproducible
  answer.
* **What a judge costs.** A suite of N cases is N replays today; a judge makes it **2N model
  calls**, with the second N spent re-reading output the first N just produced. On the local-first
  install this product is built for, that is the difference between a suite you run on every change
  and one you schedule.
* **What it would be judged by.** `src/replay.py` runs a case at `temperature=0.2` when the
  receipt has no sampling recorded. A judge on that path is **non-deterministic by construction**,
  and the same suite would score differently on a re-run with nothing changed — which is the one
  failure an eval harness may not have, because a moved number is the signal it exists to give.
* **Whose model.** There is one endpoint chain here. Absent a second, explicitly configured
  endpoint, the judge is the model under test **grading its own homework** — and `Law 16` closes
  the obvious way out: a cloud judge by default is clause 4 arriving through a side door.
* **Demand.** `eval_suites` ships empty and nothing in the tree writes one. There is no suite
  today whose question the five deterministic checks cannot express.

### The defect this row found on the way to "no"

`validate_suite` validated the keys inside `case["expect"]` against an allowlist and **ignored
everything else**. A suite carrying `{"judge": {"model": "gpt-4o"}, "cases": [...]}` therefore
validated clean, ran, and returned a pass rate computed entirely from the deterministic checks —
the operator's judge never called, and nothing in the result saying so. That is this row's `Verify`
line failing in the direction nobody checks: **silently scored some other way**, and scored green.
Refused now, at validation, before a model call is spent.

### What it costs

*"Is this summary better than that one"* stays unanswerable here. That is a real question and this
harness does not answer it; an operator who needs it writes `contains`/`regex` assertions about the
properties they actually care about, which is a weaker instrument and an honest one.

### What reopens it

* A judge endpoint that is **separately configured** — a different model from the one under test,
  at a temperature the operator sets, with the model and settings reported beside the score. That
  is the shape `P14-08`'s `Verify` describes and it stays the bar.
* Somebody has a real suite whose question the deterministic checks cannot express. One suite is
  evidence; a hypothetical is not.
* A judge whose verdicts are **reproducible** on this stack — pinned model, temperature 0, seeded
  — measured over the same 10,000 repeats above. If it answers identically, the determinism
  objection is gone and only the cost one remains.

## D-2026-09-18-03 — discovery is a switch the operator throws, and the answers are what the allowlist gates

*`P17-10`. Everything else the network agent does is a read: `/whoami` asks a socket for its own
source address, `/neighbours` opens `/proc/net/arp` or calls `GetIpNetTable`, `/reach` opens one
TCP connection to an address the operator already named. Discovery is the first thing in this
phase that **sends**, and what it sends is multicast — every device on the segment receives it.
Two decisions follow from that and neither is obvious enough to leave implicit.*

**Decided: `/discover` ships OFF.** Not off in an example config — off in
`DiscoveryPolicy.__init__`'s default, off in `Handler.discovery_policy`, and off in
`discover()`'s own no-argument call, so a wiring somebody forgets fails closed rather than open.
`--discover` (or `PANTHEON_NETAGENT_DISCOVERY=1`) is how an operator says yes, and the server logs
it at `WARNING` on startup exactly the way `--allow-exec` is logged, because it is the other thing
this process does that the rest of the network can notice.

The argument is not that mDNS is dangerous. It is that a self-hosted AI workspace which begins
broadcasting service queries onto its owner's network **because it was installed** is a surprise,
and a surprise on a managed segment is one somebody's IDS writes down and somebody else has to
explain. `Law 16` is about not reaching outward without being told to, and `Law 17` says LAN-to-LAN
is fine — both are satisfied by an operator who turned it on, and neither is satisfied by a
default. `P17-03` already made the same call in the smaller case, refusing to expand a CIDR into a
sweep; this is that reasoning at the point where it costs a feature being on.

**Decided: the allowlist filters the ANSWERS, and the filtering is stated.** A broadcast cannot be
gated the way a target can — the question reaches the whole segment whatever we do — so claiming
the allowlist bounds the *question* would be a lie about the control. What it bounds is what may be
*reported*, and `seen_total` and `withheld` are printed beside the rows for the same reason
`/neighbours` prints them: a filtered list that looks complete sends an operator hunting a fault
that is actually a narrow allowlist.

**Decided: DHCP leases are not built.** The row offered them and the answer is no. The leases are
the router's, so reading them means credentials for a device whose API is per-vendor and
undocumented — an integration, not an observation, and `P17-05` keeps that risk class out of this
package. What a router volunteers over SSDP *is* on the segment and *is* reported. The line is:
we read what is announced, and we do not log in to anything.

### What it costs

An operator who wants discovery has to read one line of the README and restart the agent with a
flag. `/discover` answers `403` until they do, which will look like a bug to somebody for about
five seconds — which is why the refusal says `--discover` and names the environment variable
rather than saying "forbidden". The alternative cost is a product that scans its owner's network
on install, and that is not a trade.

### What would reopen this

* The owner says discovery should be on by default. It is his network and his call; the code is one
  default away and the reasoning above is what he would be overruling.
* A discovery path gains a parameter that names a destination. Then the SSRF argument in
  `netagent/discovery.py` no longer holds by construction and has to hold by check, which is a
  weaker thing and needs saying out loud.
* Somebody implements the SSDP `LOCATION:` fetch. That is not an extension of this decision, it is
  its opposite: an HTTP request from the process that has the LAN to an address chosen by whatever
  answered the broadcast.

## D-2026-09-18-04 — the product noun moves; the identifiers stay where they are

**What it decides.** `D-2026-08-26-05` renamed Cookbook to Forge. It did not say what *"Cookbook"*
means, and the 3,529 occurrences it counted are at least seven different things with seven
different costs. This records the line the sweep drew, so the next pass does not redraw it.

**Moved — the word a person reads.** Rail and window labels, task categories, toast text, HTTP
error bodies, slash-command help and usage, agent-visible tool descriptions, and the docs. 261
replacements across 51 files. Measured by a rule rather than a list: the standalone capitalised
word, which no identifier in this tree matches.

**Not moved, and each is a different reason.**

| Category | Why it stays |
|---|---|
| Route paths (`/cookbook`, 17 × `/api/cookbook/*`, the codex + Claude agent surfaces) | A contract with an existing install, a saved `api_call`, and two shipped integration skills. `Law 1` makes a rename **two** routes per endpoint, not one. Its own row. |
| Persisted keys (`data/cookbook_state.json`, `cookbook-last-state`, `cookbook-tasks`, `cookbook_dl_tab_folded_v1`, the `cookbook:read` / `cookbook:launch` token scopes, the `open_cookbook` keybinding id) | Something the user's install already holds. Renaming without a read-old path resets their data; with one, it is a migration needing its own evidence. |
| `cookbook_serve` | A built-in action key stored in task rows. `FORBIDDEN` Part 1. |
| Element ids, CSS classes, JS module filenames | Styling and wiring, in `static/index.html` and `static/style.css`; `data-modal-id` is `FORBIDDEN` Part 1. Labels and ids move in one edit or not at all. |
| `Pantheon-Cookbook/1.0` | An outbound User-Agent. A wire header is not a label. |
| `recipe` | `D-2026-08-26-05` already ruled: a vLLM recipe genuinely is a parameterised launch config. |

**What was made to keep answering** (`Law 1`). `/cookbook` and `/cook` still open the panel beside
the new `/forge` — **one** command entry with the old names as aliases, not a second command, so
the help text and the dispatcher cannot disagree about which exists (`Law 14`). `open_panel
cookbook` still reaches the same branch as `open_panel forge`, because a model quoting an older
conversation must not hit a dead switch.

**One read-old-write-new path was genuinely needed**, and it is the one nobody would have predicted:
the schedule mirror creates a **calendar by name**. Writing `Forge` while looking only for
`cookbook` gives an existing install two calendars with half its mirrored serves in each. It now
writes `Forge` and matches either, and it does not rename anybody's calendar behind their back —
that is the user's data and theirs to rename.

**The general form, which is the part worth keeping.** A rename has a *label* half and an
*identifier* half, and they are not the same work. The label half is reversible, testable by one
derived rule, and worth doing in one sitting. The identifier half is a migration per key, and
bundling it into a label sweep is how a rename becomes a data-loss incident. When a row says
"rename X", ask which half it means before touching anything.

**What would reopen this.** `B471` — `Forge` already denotes Stable Diffusion WebUI Forge, which
this product detects by name and serves. If the owner reopens `D-2026-08-26-05`, the label half is
one rule re-run and the identifier half was never touched, which is the other reason to have kept
them apart.

## D-2026-09-27-01 — the MCP presets live inside the MCP form

**Asked.** `P8-45` was blocked on `Law 14`: fifteen presets (fourteen with setup walkthroughs) sat
in unreachable code in `static/js/admin.js`, while `static/js/settings.js` already shipped a working
MCP form (`P8-46`). Should the presets feed that form, or get a surface of their own?

**Decided by the owner, 2026-09-27: inside the MCP form.** A "Start from" picker in the existing
Settings → MCP add-server form fills its own Name, Transport, Command, Arguments and Env and shows the
preset's setup steps in place. One place to add a server, not two. The catalogue has one home
(`static/js/settings/mcpPresets.js`), imported by both files that read it.

**What it cost.** A person browsing for "what can I connect?" finds the catalogue only by opening the
add-server form. A gallery would have been easier to discover and would have been a second way to add
a server, which is the defect `Law 14` exists for.

## D-2026-09-27-02 — `P8-48` is a description override; the schema editor is dropped

**Asked.** `P8-48` shipped its annotation half and stopped at the schema editor on a measurement:
`McpManager.call_tool` passes arguments straight to the server, which enforces its own `inputSchema`.

**Decided by the owner, 2026-09-27: re-cut to a per-tool description override.** An admin can rewrite
what the model is told a tool does, stored beside the per-tool `read_only` override, read by every
channel that tells the model about a tool. The input-schema editor is dropped: an edited schema would
change only what the model is told — narrowing refuses nothing the server accepts, widening produces a
server error the operator cannot trace, and either way the product tells the model something false
about a third party's tool. A test sends a tool arguments its own schema forbids and shows them
arriving untouched; it goes red the day client-side validation exists, which is when this reopens.

**What it cost.** An operator who wants to hide a parameter from the model cannot. They can say in the
description not to use it.

## D-2026-09-30-01 — skills are stored once and grouped by reference; a repository imports as a package; Skills get their own window

**Asked.** The owner, 2026-09-30: *"adding a multi-layer skill package also does not build its
segmented 'category' and group skills together... Which it should. Honestly we need to revamp the
'Skills' entirely... under brain... These should be groupable - either assembled as a preset package
... - or custom grouped as well. Groups that have skills that may overlap, should these be
duplicated? Or cross-referenced? What is better to do here because as of right now - as standard
practice (in mcp's) - I duplicate them."* Four questions came out of it, and he answered each.

**Decided by the owner, 2026-09-30:**

1. **Reference, with Fork for a deliberate copy.** A skill exists once; a group is a list of names.
   Recommended because a skill's `name` is its identity, folder and API id (`FORBIDDEN.md` Part 1):
   two copies need two names, the model's catalogue lists both, retrieval scores both, both are
   injected, and the nightly de-duplication flags one of them — while every edit, version, test and
   audit lands on one copy and the other goes stale (`Law 7`). Duplicating in MCP configs is forced
   by their format — each client's config is its own file with nothing to point at — and Pantheon
   has one registry. The one copy that is right is the one a person means to diverge: **Fork**, a
   new name, with where it came from written in its body.
2. **A repository imports as the whole package, even when `--skill` names one.** The package is the
   repository (`owner--repo`), its sections are the ones its `.claude-plugin/marketplace.json`
   declares, and each skill is filed under its section's category (the package's own, when it
   declares one). A link to one skill's folder still imports just that skill, filed under its
   package. Re-importing refreshes in place and keeps what a person decided (status, confidence).
3. **A group organises and filters, and switches its skills on and off as a set.** Scoping a chat
   or an agent to a group, and exporting a group as a bundle, were offered and not chosen. **Off
   wins**: a skill is left out of what the model is shown when its package or any group it is in
   is off, and the card says by what.
4. **Skills get their own window (`P9-06`), opened from the Brain's Skills tab.** The Brain keeps
   the tab as the door; the list, the import and the hand-written form moved with their ids.

**One call made here, not by the owner, and why.** A whole package is fetched as GitHub's archive
of the repository from `codeload.github.com` — one paced request instead of one per file, and not
the 60-an-hour API. That widens the importer's host allowlist by one GitHub host, which
`FORBIDDEN.md` calls a supply-chain decision: it serves the same repository's files that
`raw.githubusercontent.com` already does, and the SSRF property is still held by the outbound-URL
check and the pinned transport, which now also caps the body while it streams (100 MB).

**What it cost.** Groups cannot hold two versions of a skill — that is what Fork is for, and a fork
is a separate skill to maintain. A repository larger than 100 MB cannot be imported whole; the
error says to link one skill's folder, which still works through the old path.

## D-2026-09-30-02 — four calls from wave three: Tab moves the focus, the qwen3 cap guards every door, compare-forge is finished, and a typed cap is raised only by asking

**Asked** by the integrator on 2026-09-30, as wave three merged; **decided by the owner** the same day.

1. **`B948` — Tab in the message box toggled Plan mode, so forward Tab never left the composer.**
   Decided: **Plan mode moves to a modifier shortcut and Tab moves the focus.** Built as Ctrl+Alt+P
   in the keybind registry (Control+Option+P on a Mac, where Option+P types a character and
   Cmd+Option+P is Chrome's Page Setup), listed and rebindable, and named on the Plan button. It
   closes `P10-06`.
2. **`B935` — the `pantheon-qwen3` default temperature cap (0.2) guarded the agent path only.**
   Decided: **cap in every mode**; a temperature the person chose is always honoured, as `P2-13`
   made the agent path. The other option, dropping the cap, was the purer un-nerf and was declined
   because the finetune is unstable above 0.2.
3. **`compare-forge` (`B913`, `B916`, `B918`, `B921`)** had been stopped and was not merged.
   Decided: **finish it.** A fresh agent did, from the committed and half-done work.
4. **A loop cap the person typed.** Decided: **the agent asks each time** — the approval card, and a
   yes raises it for that run only; the saved setting never changes. This is what `P7-12` built on
   its reading of `D-2026-09-08-04` beside `D-2026-09-10-02`; the other reading, announce and go
   ahead, was offered and declined.


## D-2026-09-30-03 — the agents get an Ubuntu workstation: a container desktop first, a VM backend next, one per person, full network, and the agent's own tools run inside it

**Asked.** The owner, 2026-09-30: *"Time to add more to the task - a far more robust coding
environment. How possible would it be to also add VM's like Ubuntu built in, that Agents can use,
with full computer use mode etc...? Configurable in settings, admin controlled.. basically a
lightweight Ubuntu environment with super basic setup for agents to interact with..."* This takes up
two parked entries at once: `DEFERRED.md` D-02 (the container station — the sandbox the threat model
has been pointing at) and D-03 (the VM station).

**Decided by the owner, 2026-09-30, in four answers:**

1. **Both backends, the container desktop first.** An Ubuntu userland with a light desktop and a
   browser, in a container beside Pantheon, driven by screenshots and mouse/keyboard (the shape of
   Anthropic's own computer-use reference). A real VM (QEMU/KVM, with a remote-machine option that
   covers Proxmox and libvirt) follows as a second backend behind the same protocol, so nothing above
   the protocol knows which one it is talking to.
2. **One workstation per person, kept**, with *Reset to clean*. Installed tools and files survive
   between chats, like a dev box.
3. **Full network access** — the internet and the LAN — as the default. The recommended answer was
   *internet yes, home LAN no*; the owner chose full, and it is a setting an admin can narrow
   (`P20-06`). The adversary this accepts, named (`Law 17`): an agent steered by injected content
   runs code that reaches devices on the owner's network. `P17-01` measured that a container on the
   owner's Docker Desktop cannot reach the LAN at all (on 2026-09-11; on 2026-10-01 it could — `B975` — and `P20-06` measured the gate either way), so whether *full* reaches it there is measured
   in `P20-06`, not assumed.
4. **When the workstation is on, the agent's `bash`, `python` and file tools run inside it**, not in
   Pantheon's own container — which closes the threat model's largest acknowledged gap. Where they run
   today stays one admin switch away (`workstation_route_tools`, on by default once the workstation
   is on); with it off, or the workstation off, nothing changes from today (`Law 1`). `host_shell`
   (`P17-11`, the machine itself) is a third place and is untouched.

**Calls made here, not by the owner, and why.**

- **"One per person" is one Unix account and one X display per person inside one workstation
  container**, not one container per person. A container per person needs Pantheon to create
  containers, which needs the host Docker socket — root on the host (`FORBIDDEN.md`: the host-Docker
  flag stays off). Unix accounts need nothing from the host. The isolation between two people is
  therefore Unix permissions, not a container boundary; the VM backend is the stronger boundary when
  that matters.
- **The agent may use `sudo` by default**, so *super basic setup* can install what a task needs. With
  it on, one person's agent can read another's home, and the Settings panel says so beside the switch.
- **The workstation speaks one small HTTP protocol** (`workstation/protocol.py`), served by a
  standard-library daemon inside it (`workstation/agentd.py`) that imports nothing from Pantheon —
  `netagent`'s rule — so the same daemon runs in the container, in a VM, or on any machine an admin
  points Pantheon at. Pantheon imports the protocol module rather than restating it (`Law 7`); the
  client is `src/workstation_client.py`, beside `src/netagent_client.py`.
- **The live view is a screenshot stream, not VNC, for now.** Measured 2026-09-30: Pantheon serves no
  websocket today — `uvicorn` is installed without `websockets` or `wsproto` — so noVNC would need a new
  dependency, and widening dependencies is its own decision. A person watches the same screenshots the
  agent sees, a few a second, unchanged frames skipped, and takes over by clicking and typing into
  them through the same input route. It needs nothing new on either side, and VNC stays open as a
  later row if the frame rate is not enough. *Superseded 2026-10-31 by `D-2026-10-31-01`: the owner chose
  KasmVNC's live stream, `websockets` is pinned for it, and the screenshot stream is now the
  fallback where there is no stream.*
- **Zero-config pairing.** The daemon writes its token into a volume only the two services mount; an
  environment variable overrides it. No token to paste.
- **Admin-controlled, role-granted.** An admin turns it on; `can_use_workstation` (default off, on for
  admins) decides who else may use it.

## D-2026-10-01-01 — four calls the workstation's first wave raised: the old shell switch retires for non-admins, the shell keeps its folder, the backup drops pairing keys, the workspace is a folder in the workstation

**Asked**, 2026-10-01, after wave A of `P20` landed; each was filed as a row needing the owner.

1. **`B966` — `can_use_bash` grants a non-admin nothing.** *Retire it for non-admins.* The switch is hidden
   for non-admins in Settings → Users with a sentence pointing at the Workstation permission; Pantheon's
   own machine stays admin-only, which is what the non-admin blocklist already enforced.
2. **`B962` — the tmux persistent shell is unreachable.** *Keep the working folder only.* Each chat
   remembers its shell's working directory, on Pantheon's machine and in the workstation alike;
   environment variables still reset per call. Predictable, and covers `cd` then work.
3. **`B958` — the backup carries every secret.** *Leave out the keys that re-pair on their own.* The
   workstation token (and any setting of that kind) is dropped from the export; provider API keys stay,
   because a restore needs them, and the export says so where it is offered.
4. **`B968` — the workspace picker names a folder the workstation never sees.** *A folder in my
   workstation.* With the workstation on, the picker lists folders in the person's workstation home and
   the routed tools start there.

## D-2026-10-01-02 — a non-admin's agent may organise their own documents

**Asked**, 2026-10-01, after `P21` landed (`B995`): `manage_documents` is in `NON_ADMIN_BLOCKED_TOOLS`, so on a
multi-user install `P21-02`'s folder actions reach only admins, though every action is already scoped to the
caller's own documents.

**Decided by the owner:** *Yes, their own docs.* `manage_documents` opens to non-admins; every action stays
owner-scoped, and **a big move or a delete still waits for the person's approval** — which makes `B994` (the
agent's `tidy` and `delete` run with no preview) part of the same change, not a separate nicety: the
promise in the answer is only true once both ask first.

## D-2026-10-01-03 — Pantheon's own container reaching the LAN is accepted and said; the seeded document tidy proposes and never deletes

**Asked**, 2026-10-01, two calls the workstation and documents follow-ups raised.

1. **`B975` / `D-2026-09-10-01`'s reopen clause.** Measured 2026-10-01 on the owner's Docker Desktop 29.7.2:
   Pantheon's own container reaches his LAN (router `:80`/`:443`, the host's `:445`); the earlier design assumed
   it could not. **Decided: accept it and say it.** Pantheon needs the LAN to reach model servers on other
   machines; URLs that arrive in content are still refused by the SSRF validators (untouched), so what reaches
   the LAN is an admin's own shell in Pantheon with the workstation off or not routing — `THREAT_MODEL.md`
   Known Gap 1 says so. No gate in front of Pantheon's container. `D-2026-09-10-01` is answered rather than
   reopened.
2. **The seeded "Documents Tidy" task** (`HOUSEKEEPING_DEFAULTS["tidy_documents"]`) hard-deletes what it judges
   junk after every fifth new document, unasked. **Decided: propose, don't delete.** It builds its list and
   sends a notification the person opens; nothing is deleted until they apply it — the same promise
   `D-2026-10-01-02` makes about the agent, kept by the automation too.

## D-2026-10-01-04 — three calls from wave five: the agent's own step-limit reply is trusted, the operator's token ceiling wins everywhere, and a kept document stays kept

**Asked**, 2026-10-01, from rows the fifth wave stopped on.

1. **`B930` — a successful `manage_settings` call arms the untrusted-content gate with the tool's own words.**
   *Trust only step-limit replies.* A `manage_settings` call recognised as a loop-cap request
   (`loop_cap_request`), whose reply Pantheon builds entirely from integers, does not arm the post-external
   gate; every other result is classified as before, and the gate itself (`FORBIDDEN.md` Part 2) is unchanged.
2. **`B934` — `local_inference_max_tokens` reaches only the agent path, and local MiniMax gets a literal 2048.**
   *The operator's ceiling wins everywhere.* A ceiling an operator typed applies on every door (chat, Agent
   mode, the API) and replaces the 2048 loop guard; an install where nobody typed one sees no change.
3. **`B1006`'s Keep is not remembered** (filed by `w5-docs`). *Remember Keep.* A document the person kept is
   marked kept and is not proposed again unless it changes.

## D-2026-10-01-05 — the Workbench: one document per workflow, picked fields not code, code in the workstation, and a step that needs a yes waits for it

**Asked.** The owner, 2026-10-01: *"Hows our big workbench coming along? Have we started that at all? The n8n
replication (function and direction, not an exact copy) along with the skills and mcp development center?"*
Measured first: `P8` is 52 of 53 and built engines and forms, not the room (`ROADMAP.md` § P22's preamble).
Four direction calls shape `P22`; each was put with the alternatives and the cost of each.

**Decided by the owner, 2026-10-01, in four answers — each the recommended one:**

1. **A workflow is one document, started by one task.** A named, versioned graph in its own table; the trigger
   stays a `ScheduledTask` (`task_type="workflow"`), so every scheduling, gating and dry-run rule applies
   unchanged. Task chains are not migrated: they keep running, show on the same canvas, and convert only when a
   person asks, with the old chain kept (`P22-06`). Not chosen: chains forever plus an edge table (nothing groups
   one run; fan-out and merge fight the one-run lock), and replacing chains by migration (breaks `Law 1`, webhook
   URLs bound to task ids, and run history). The cost accepted: two "what runs next" paths coexist until chains
   are shown to run identically through the walker.
2. **Data moves by picking a field from a list, with simple logic.** Path-only references
   (`{{ steps.<node>.data.<path> }}`, dots and indexes, no calls, no arithmetic), If/Switch/Set over a closed
   operator list, an explicit For-each, and a Code node as the escape hatch. Not chosen: n8n-style JavaScript
   expressions (untrusted values inside code that runs, and a language to learn — `Law 15`), and leaving the model
   to read the previous step (today's state). The cost accepted: no inline arithmetic outside a Code node.
3. **Code nodes, and MCP servers being built, run in the person's own workstation** (`P20`). A node is greyed
   with the reason when the workstation is off or the person may not use it. A server built there is registered
   only through the existing admin route; no new network path. Not chosen: Pyodide in the browser (runs only
   while the tab is open; a second Python), and Pantheon's own process (admin-only, the gap `P20` closed).
4. **A step that needs a yes waits for it, and a step the author configured runs.** A run that reaches an
   approval parks as `waiting` and the person answers from a notification; Allow resumes once and Deny takes the
   error port. A deterministic node (HTTP through an Integration, an MCP tool, a built-in action) is the
   author's decision and runs without a card when outside data fills only its `value` slots; destination,
   command, recipient, URL and host slots can never be mapped. Every step a model drives is gated exactly as
   today, and no standing approval survives taint (`D-2026-08-29-02`, `FORBIDDEN.md` Part 2, unchanged).
   **The adversary this accepts, named (`Law 17`):** whoever writes an inbound mail or webhook body chooses the
   words of a message the author already decided to send, to a destination the author chose — a hostile string
   delivered verbatim into the owner's own channel. They cannot choose the tool, the destination or a command.

**Taken as minor, the expert default:** the canvas is hand-built (SVG edges, DOM nodes, nothing vendored —
`P22`'s preamble weighs Drawflow, LiteGraph and Rete); the person-facing noun moves from *Workshop* to
*Workbench* while identifiers stay (`D-2026-09-18-04`); one workflow still runs once at a time (`B674`); the node
palette offers a person only what their agent can already reach. **Still the owner's, asked when reached:** a
short *Start from* list against `DEFERRED.md` D-07 (`P22-24`).

## D-2026-10-02-01 — a workflow step's question waits twelve hours, and a local server that has less room answers shorter rather than not at all

**Asked**, 2026-10-02, from the Slice C/D design (`P22-17`) and from `B1029`'s follow-up (filed by `w8-agent`).

1. **How long a parked workflow step's approval card waits.** *Twelve hours for workflow cards.* A separate
   `workflow_approval_timeout_seconds`, default 12 h, settable from 30 s to 24 h through the same four-layer resolution
   as `approval_timeout_seconds`; the approval store's `create` takes an optional `ttl_seconds`, clamped to the store's
   own bounds. Chat cards keep their 10-minute default. The seal, single use and owner binding are unchanged
   (`FORBIDDEN.md` Part 2). Not chosen: one deadline for every card, which lapses an overnight question unless the
   chat deadline is raised too.
2. **When a local server enforcing its window has less room left than a preset's reply length.** *Ask for what fits.*
   When the server refuses and states what it can serve, the request is sent once more asking for exactly that, even
   below the preset — the preset stops being a floor in that one case (`servable_max_tokens`' floor becomes 1). It
   never asks for more than was sent, so a typed ceiling still bounds it. Not chosen: keeping the preset as a floor
   and trimming the conversation harder so it always fits.

**Addendum to `D-2026-10-02-01` §1** (from `B1102`, 2026-10-02; recorded at `integrate-g`): a plain scheduled Prompt task's run now parks on its card as a workflow step's does, so its card waits `workflow_approval_timeout_seconds` (12 h) too; chat cards keep their ten minutes. The seal, single use, owner binding and the post-external gate are unchanged.

## D-2026-10-02-02 — the Workbench's last slices: example sentences to start from, the Skills window kept beside a Skills room, and a workstation-built MCP server runs in its author's workstation

**Asked**, 2026-10-02, from the Slice E/F design (`/work/notes/SLICE-EF-DESIGN.md` § 6) for `P22-19` … `P22-24`.

1. **`P22-24`'s *Start from* list, against `DEFERRED.md` D-07 (no template gallery).** *Example sentences.* At most six
   example sentences under *Describe it*; picking one fills the box and the drafter (`P22-19`) builds it from the
   person's own palette. Nothing is installed from a catalogue and nothing is fetched — the shape
   `D-2026-09-27-01`'s MCP presets set inside a creation form. D-07 stands for bundled workflow documents. Not chosen:
   bundled workflow files (most arrive "missing X"; closer to a gallery), or no list.
2. **The Skills window and the Workbench's Skills room.** *Keep both* — the owner's answer, against the recommended
   retirement. `#skills-modal` stays a window of its own, opened from the Brain's Skills tab as `D-2026-09-30-01` §4
   recorded, and the Workbench gains a Skills room that mounts the same Skills module — not a copy of its code. That
   makes `skills.js` mountable into a host (its document-wide id wiring scoped to the host it is given), so one module
   serves two places and they cannot drift (`Law 7`); a change made in either is the other's at once, because both read
   the same store. The cost accepted: the host-scoped refactor of a 3,680-line module.
3. **Where an MCP server built in a workstation runs once an admin registers it.** *In its author's workstation*,
   through a relay — no workstation code runs as Pantheon and there is no new network path (`D-2026-10-01-05` §3).
   Accepted: a short process start per call, no state between calls, tools down while the workstation is off, and the
   server running in its author's account when another person's agent calls it. Registration stays the existing admin
   route's, and the MCP command/argument/env validation (`FORBIDDEN.md` Part 2) is unchanged. Not chosen: copying it into
   Pantheon's data volume to run as the app user.

## D-2026-10-02-03 — the repository is public and stays public; Pantheon gets a simple mark of its own; the search files keep their credit without a change notice

**Asked**, 2026-10-02.

1. **The repository's visibility.** Measured from the owner's machine (`gh api repos/ImPanick/pantheon`, 2026-10-02):
   `private: false`, `visibility: public` — while `D-2026-09-08-06` recorded *"prime it, but dont flip that switch
   yet."* Asked whether that was intentional: **yes — it stays public.** The ship line's blocking set (`SHIP-LINE.md`
   § 3) is therefore live work, not preparation, and its security rows go first. Measured in the same call:
   *Private vulnerability reporting* is enabled (`{"enabled": true}`), which is what `B357` waited on.
2. **Branding (`B71`, `P0-13`).** *An agent makes a simple mark*: a typographic "Pantheon" wordmark and a simple
   geometric icon, as SVG with PNG renders, for light and dark, replacing upstream's artwork wherever it ships (the
   macOS app icon included). The owner may swap in artwork of their own later; nothing depends on this design.
3. **`P0-16` — `services/search/`.** *Credit only, no change notice.* The nine files carry upstream Odysseus's
   attribution to Tongyi DeepResearch in `CREDITS.md` and no Apache-2.0 §4(b) notice, because they contain no
   DeepResearch expression and are unchanged — a notice saying they were changed would be false. The eight files that
   do derive from DeepResearch keep theirs.

## D-2026-10-02-04 — this release is 0.2.0, the source link points at the public repository, and the landing page is rewritten for Pantheon

**Asked**, 2026-10-02, from `P10-12`'s release notes (agent `f-release`), `f-claims`' and `f-release`'s source-link rows,
and `f-brand`'s landing-page row.

1. **The release's number.** `CHANGELOG.md` heads `[0.1.0]` dated 2026-09-17 for a release never tagged, while
   `P20`–`P22` landed after it. *Call this release 0.2.0* — the owner's answer, against the recommended re-dating of
   0.1.0. `[0.1.0]` stays as the historical heading it is; `APP_VERSION`, the release notes, the CHANGELOG section,
   `SECURITY.md`'s version line and every other declaration `tests/test_one_version_string.py` holds together move to
   `0.2.0`. Cutting the tag is a separate act and waits for the owner's word.
2. **The AGPL §13 source offer.** *Point it at the public repository by default*: `source_url` defaults to
   `https://github.com/ImPanick/pantheon`, so an unmodified install offers its source; `PANTHEON_SOURCE_URL` still
   overrides it, and the docs say that a modified copy must point it at its own source. The rule that a `*_url`
   default ships empty (`.pantheon/check-destinations.py`) gains this one named exception, with the reason.
   Supersedes the empty default `P0-17` shipped "until the repository is public" (`D-2026-09-08-06`).
3. **`docs/index.html`.** *Rewrite it for Pantheon*: a short page in the project's own voice, crediting Odysseus,
   using the README's pictures and the new mark, loading nothing from another site (`Law 16`). Upstream's first-person
   story, slogan, third-party avatars and missing videos go.

**Addendum to `D-2026-10-02-03` §3** (from `f-claims`, 2026-10-02): of that ruling's two reasons, "unchanged" no longer
holds — Pantheon added SPDX lines to all nine `services/search/` files and changed `core.py` and `providers.py` — while
"no DeepResearch expression" still does (zero matches for the four Tongyi names). §4(b)'s notice is owed on modified
files *of the licensed Work*; files containing none of it are not that Work, so the ruling stands on the second reason
alone. Recorded so the ruling is not read as resting on a fact that has since changed.

## D-2026-10-03-01 — the audits become fix waves: one back stack, one name per thing

**Asked**, 2026-10-03, after the owner's audits (*"Some functions are extremely wonky"*): eight auditors produced
`Doc1-Mechanism-report.md` (134 findings, 0 P0) and `Doc2-UIUX-audit.md` (≈130 distinct, plus 62 text rewrites).

1. **Start the fix waves now** — all six of Doc 2 § 6 in parallel, with Doc 1's mechanism findings riding the wave
   that owns their files, and a seventh lane for server-side operations (database, service worker, idle detection,
   log noise). Back/navigation merges first; every other wave's "way back" assumes its stack.
2. **One back stack.** Everything that opens pushes one entry and one browser history entry; the browser's or
   phone's Back, Escape and a `←` in the window header all pop the innermost layer (menu, then panel, then window),
   returning to the screen and tab you came from (Skills → `← Brain` on the RAG tab). Escape in a text field first
   leaves the field. Each top window has its own URL, so reload brings you back. Back never leaves the app while a
   window is open.
3. **One name per thing:** **Brain** (not Memory), **chat** (not session or conversation), **MCP & Integrations**
   (never just "Integrations" for that room), and **Forge** (already `D-2026-09-18-04`). Library vs Documents was not
   chosen: unchanged. Names change where a person reads them; stored identifiers stay (`D-2026-09-18-04`'s rule).

*Amended 2026-11-01 by `D-2026-11-01-03`:* **Conversation**, capitalised, is the name the owner gave the switch that
has the agent say its replies out loud. It names a switch, not a chat, and a chat is still a chat.


## D-2026-10-07-01 — version up; Hugging Face is an admin switch; a reply's chat holds its draft

**Asked**, 2026-10-07, with P23's eight lanes and its second round built and the owner's walk (`P23-00`) passing on
the merged tree. The owner, verbatim: *"Version up. Merge and close. My calls: hugging face should be toggleable
inside the admin settings, along with how the LLM is served etc. If that makes sense.. And for 4 yes, it creates a
draft."*

1. **Version up, merge and close.** `0.2.0` is cut: P23 merges to `main`, its rows close, and the annotated tag
   `v0.2.0` goes on the released commit — the owner's word `D-2026-10-02-04` §1 waited for.
2. **Hugging Face is an admin switch** (`B1229`). Settings → Forge holds one instance setting that gates every
   request the Forge makes to a model hub that a person did not start — catalog refresh, collections, trending, file
   lists, the agent's lookups — and a hand-started download says the switch is off rather than reaching out. **Off by
   default, existing installs included**, so a fresh or upgraded install reaches nothing on its own (`Law 16`; the
   0.2.0 notes' "nothing reaches the public internet"). Ollama's library is behind the same switch, because opening
   the Forge reached ollama.com too; splitting them is one more setting if wanted. *"How the LLM is served"*: the same
   panel gathers doors to every serving setting where it already lives (no setting copied, `Law 7`); moving them into
   one place is filed as its own row.
3. **A reply's chat holds its draft** (`B1234`, the owner's "4 … yes, it creates a draft"). Pressing Reply and then
   switching chats with the draft still open keeps the "Email: …" chat in the list — it is where the draft lives — and
   it goes when the draft is sent, deleted or closed empty (`P23-08`).

## D-2026-10-07-02 — no fabricated model; always authentication; a hidden Library guides to the archive

**Asked**, 2026-10-07, after P23 closed: the open owner calls `B1259`, `B1181` and `B1194`. The owner, verbatim:
*"B1259 - never populate a fabricated model. Started a chat with no model fails clearly, and states why. Pantheon will
only ever show models successfully enumerated... including models pulled from successful api link with openai, and
anthropic etc. B1181 - there is always authentication. What's toggleable is registration. We keep it this way. Hiding
library should guide archives."*

1. **No fabricated model** (`B1259` and wider). A model is offered — in the picker, a default, the Forge, a task, a
   workflow step, the agent — only when an enumeration that succeeded named it: a local server's model list, what is on
   disk, or a provider's own list call (OpenAI, Anthropic and the rest) on a key that answered. No built-in list of
   model names stands in for one, and an endpoint whose listing failed says it is not answering instead of offering
   what it once listed. A chat started with no model fails at once and says why, with the door to add one. With the
   Forge's hub switch off, serving a model that is not on disk does not let the engine fetch it.
2. **There is always authentication** (`B1181`). No install runs without sign-in; what an admin toggles is
   **registration** — whether new people may create their own accounts. A no-login mode is not a configuration
   Pantheon offers, so `B1181`'s premise is withdrawn rather than fixed.
3. **A hidden Library guides to the archive** (`B1194`). Hiding the Library takes documents away, not the chat
   archive: the archive keeps a door of its own, and a hidden Library reached anyway says where archived chats are.

## D-2026-10-09-01 — a chat's approval mode, agents that act, and the phone's missing controls

**Asked**, 2026-10-09, after the day's seven fix lanes. The owner, verbatim:

> **1.** Yes, and if the user enabled full automation; it will skip asking and just run the command. These should be
> per-chat session scoped. Much like your "permission" - with Auto and manual approve..
> **2.** Agents should agent.
> Also, on mobile there's no way to change between agent and chat mode. (Screenshot attached) - need more controls
> for the mobile side.

1. **A person's own saved material does not arm the blocked-effect gate** (`B1324`, and `B1328` with it — the owner's
   "Yes" to the question asked that day). One pinned memory made every agent run ask before a privileged effect, and
   the card called the person's own note *external context*. The gate's subject is content that arrived from outside
   — a web page, a fetched document, an email, a tool's output. The person's own memory, their own notes and their
   own installed skills are not that, and saying they are made the gate's verdict constant on any install that uses
   memory, which is a verdict that says nothing (`Law 10`).
2. **A chat has an approval mode, and the person sets it per chat.** Two settings, in the chat the person is in:
   **Manual approve** — today's ladder, where a stop condition raises a card and waits — and **Auto** — the agent
   runs the step without asking. It is the person's own act, per chat, like a permission mode; a new chat starts at
   the install's default, which is **Manual approve**, and an admin decides whether a person may turn Auto on at all.
   While Auto is on the chat says so, in a place the person cannot miss.

   **What Auto gives up, written down rather than glossed.** The blocked-effect gate exists because a page or a tool
   result can carry an instruction (`FORBIDDEN.md` Part 2: *prompt injection → privileged action*). With Auto on, in
   that chat, a privileged effect that follows outside content runs without a person seeing it first. That is the
   trade the owner is making deliberately and per chat, and it is the only control this decision moves: the approval
   store's seal, TTL, single-use consumption and owner binding, the MCP command/arg/env validation, the SSRF
   validators, `OutboundHostLimiter` and `require_admin` are untouched, and every effect is still recorded. Auto is
   never a default, never install-wide, and never inherited by a new chat.
3. **Agents act** (`B1327`). Between the two wordings of the agent's *bias toward action* rules, the one that pushes
   the model to do the work and report is the one that ships. An agent that asks a question it could have answered,
   or stops to check something it was told to do, is the defect — not the risk the asking was meant to avoid.
   Approval is the gate's job, and §2 is where a person says how much of it they want.
4. **The phone gets the controls the desktop has.** The Agent/Chat toggle is dropped below a 340 px chat bar and
   nothing replaces it, so on a phone there is no way to reach the mode at all. Every control that decides what a
   turn does — the mode, the approval mode of §2, the model, the context reading, Plan, Web, Shell, the persona —
   is reachable on a phone, by a person using one thumb.

## D-2026-10-14-01 — the whole tool surface reaches the model on both channels

**Asked**, 2026-10-14, with the owner's second report of the same symptom: *"The LLM's use of tools is still very
much intermittent... even with its own MCP's provided. Ensure its capable of using Pantheon's entire suite of
tooling and skills etc.."* — the same sentence the `fx9`–`fx11` wave was built to answer (`SHIP-LINE.md` § 7).
Four rows were put to the owner with a recommendation on each; three were ruled as recommended and **one was
overridden**, which is recorded here as it was given rather than as it was proposed.

1. **`B1357` — the six fenced-channel-only built-ins get function schemas.** Five email drafting tools
   (`draft_email`, `draft_email_reply`, `ai_draft_email_reply`, `search_emails`, `download_attachment`) and
   `generate_image` reached the model through the prompt fence and were absent from the request's `tools` array, so
   whether the person could ask for a reviewable draft depended on which model they had picked. `send_email`, which
   sends immediately with no review, was reachable on both channels, and its own schema tells the model to prefer
   `draft_email` — so the prompt ordered a tool one channel could not call, and the cost fell on the side that
   matters. Both channels, for all six.

2. **`B1340` — integration prompt text is the person's own material.** It moves to `own_context_message`, so it
   stops arming the post-external blocked-effect gate. This extends `D-2026-10-09-01` §1 to the fourth store that
   ruling did not enumerate, on that ruling's own principle: *the gate's subject is content that arrived from
   outside*. An integration's `name` and `description` are typed by the person in their own install, and Pantheon
   writes the sentence around them. The laundering question is answered where §1 answered it — at the **write** —
   and the check that nothing can set an integration description on the agent's behalf is part of the work, not an
   assumption.

3. **`B1345` — plan mode grounds a plan before it asks about it.** `PLAN_MODE_DIRECTIVE` ends *"IF THE REQUEST IS
   AMBIGUOUS, ASK"* while the same prompt hands the model 25 read-only tools and tells it to ground the plan with
   them, so a question on round one is a question asked before reading the file that would have answered it. It
   gains *"ground it with the read-only tools first; ask about what they could not tell you"*. This is
   `D-2026-10-09-01` §3 applied to the one mode whose prompt states the opposite as policy; `ask_user` stays
   available and plan mode stays exempt from both supervisors — what changes is which it is told to reach for first.

4. **`B1390` — the three vault tools get both channels** (*overriding the recommendation to retire them*). The lane
   found `vault_get`, `vault_search` and `vault_unlock` in four registers and in no channel, established the
   unreachability was deliberate, and proposed withdrawing the offer. The owner ruled the other way: they are a real
   capability and the model should be able to call them. They gain a `TOOL_TAGS` entry and a function schema, so
   `dispatch_name_for` routes them and a turn may offer them. Nothing else moves (`Law 1`): `require_admin` on every
   `/api/vault/*` route, `NON_ADMIN_BLOCKED_TOOLS`, `tool_capabilities`' effects and
   `agent_stops._CREDENTIAL_TOOLS` are exactly where they were. Two things are written down rather than glossed:
   `vault_get` returns a secret's plaintext and carries a **read** effect, which the strict rung deliberately does
   not raise a card for; and `vault_unlock` takes the master password as a tool argument, which a model can only
   obtain by asking the person for it in chat.

**And the measurement rule this report changes.** The `fx9`–`fx11` wave answered the first report with a curated
census — 77 tool names, assembled by hand, reported as 76/77. A census cannot find a name its author did not think
to list, and the owner's words were *entire suite of tooling and skills*. So reachability is asserted as a
**property over every name in every register** — derived, never listed — in the shape that caught the second
defect-log leak after the first hand-written sweep missed it. The invariant, measured on `545fb9d` before this
decision: `known_tool_names()` 85, `selectable_tool_names()` 81, function schemas 75. The six of §1 are exactly
`selectable − schemas`, and the three of §4 are three of the four in `known − selectable`; the fourth,
`builtin_browser`, is a server id and not a tool, which is the one exemption the property carries.

## D-2026-10-17-01 — Auto's one exception, the window's provenance, a shortened procedure, and two deliberate defers

**Written down 2026-10-17, after the fact and that is the defect.** This id is cited by five rows and was defined
nowhere: the ruling was given, applied to all five, and never recorded, so a reader could see *what was done* and
not *what was decided*. Nothing checked it either — `check-ledger.py` validated the **ledger's** citations against
`ROADMAP.md` and `DECISIONS.md` together, which cannot notice a tracker citing a decision that does not exist.
That gap is `B1406` and is closed in the same change as this entry. The five rulings, as they were given:

1. **`B1399` — `WITHHELD_BY_CALLER` becomes liftable** (*and the recommendation was wrong*). Approved as proposed,
   and implementing it is how it was found to be wrong: `caller` is not the neutral starting set the
   recommendation assumed. `stream_agent_loop` tags one flat `disabled_tools` set `WITHHELD_BY_CALLER` and
   `routes/chat_routes.py` puts deliberate restrictions in the same bucket — incognito's `manage_memory`,
   `search_chats` and `manage_skills`, the email reader's `send_email` and `create_document`, and chat-mode
   compare's **`manage_tasks`**, which collides directly with the three names both `lift()` sites pass. Reverted.
   The half that landed is the contract sentence naming all six unliftable reasons instead of five. The fix is
   attribution at the route, which `D-2026-10-17-02` §2 rules on.

2. **`B1369` — the context window says where it came from.** `(ctx, known, basis)` with `basis` one of `reported` /
   `known_table` / `fallback`, threaded through the cache and recorded at `run_config.suite.basis`. No behaviour
   changes: a name-table window still counts as proven, because *whether it should* is a separate question and this
   ruling did not answer it. What changes is that the receipt can be read back and asked.

3. **`B1375` — progressive disclosure, the third of the three answers the row described.** A matched procedure that
   does not fit the budget is shortened to its opening steps and told how to fetch the rest, rather than dropped.
   The row offered *cut it and say so* (what shipped) and *let it through and spend the conversation* (what shipped
   before), and named a third that was more work; the third is the ruling.

4. **`B1341` — Auto has exactly one exception and it is `DESTRUCTIVE`.** This partly reverses `D-2026-10-09-01` §2's
   *no exception list*, and the reversal is the point: that ruling's argument was that a mode keeping some asks
   cannot be described in one sentence, and there is a one-sentence description with the exception in — *Auto runs
   everything without asking, except what cannot be undone.* The asymmetry decides it. The exception costs one card
   on a rare action; its absence costs an unrecoverable loss when an injected instruction lands in a chat set to
   Auto weeks ago.

5. **`B1342` — the admin's own Auto privilege is a deliberate defer, not a gap.** On a single-owner install the
   admin *is* the person: they can decline to turn Auto on, and clearing `can_auto_approve` for every account
   already forbids it to every non-admin. What is uncovered is a shared or compliance install, and there is no
   second account. The row's design answer — a **floor** rather than a default, which is the one shape that cannot
   be read as an install-wide *enable* — is recorded for whenever there is one.


## D-2026-10-17-02 — the five open design and attribution questions, ruled by the agent at the owner's instruction

**Asked and answered 2026-10-17.** Five rows were put to the owner with a recommendation on each and the owner
handed the whole set back: *"You go and just pick - eventually all of these need done anyway."* So these are ruled
here, with the argument attached, rather than applied quietly — because **§4 is a question a previous agent
deliberately refused to answer**. `B291` wrote: *"the row's own `Verify` asks for a written decision, which is the
owner's and not an agent's"*, and it was right to refuse with the authority it had. The authority has changed; the
reasoning still has to be written down, and the owner can overturn any of these by reading them.

1. **`P1-13` — elevation is a shadow everywhere, scoped by surface, not ink at low alpha.** Two theme-aware forms
   are already in `style.css` and they do not look alike. `color-mix(in srgb, var(--fg) N%, transparent)` — the
   house form, 43 uses — is *ink at low alpha*, so it is a dark shadow on the 8 light palettes and a **light glow**
   on the other **15**, because `--fg` is lighter than `--panel` there (`claude` 0.904 against 0.029). A rim light
   does read as elevation on dark UI, and that is why this was a real question rather than an obvious one. It is
   ruled against for two reasons. **It makes *elevation* mean two different things depending on the palette**, so
   no one sentence describes what a raised surface looks like in this product. And **it cannot be landed without a
   visual review of 23 palettes**, because converting 126 declarations to it changes every raised surface on
   fifteen of them. The other form —
   `light-dark(rgba(0,0,0,α_light), rgba(0,0,0,α))`, keyed off the `color-scheme` all three palette writers already
   set — takes **today's literal as its dark arm**, so the 15 dark palettes are pixel-identical and only the 8 light
   ones soften. That is `B22`'s pattern, and `B22` is the precedent: it scoped fifteen semantic tokens exactly this
   way and twelve of sixteen palettes resolved every one of them to the hex they already had. The 43 ink-form uses
   convert too, because one idiom is the point (`Law 13`) and leaving two is this row's own defect.

   **Implemented the same day, and the light arm turned out to be derivable rather than a matter of taste.** A black
   overlay at alpha α drops a panel's relative luminance to `Y(1-α)` *exactly* — compositing is linear in channel
   space and relative luminance is a linear combination of linearised channels — so the only question is what to
   hold constant between the two arms. Matching the **contrast ratio** was tried first and is wrong: today's dark
   shadows reach only **1.01:1 to 1.08:1** against a near-black panel, so a light arm matched to that would be
   invisible. A shadow is a lightness step, not a boundary, and 1.4.11 has nothing to say about it. Matching the
   **perceptual** step instead — CIE `L*`, which is uniform where `Y` is not — puts the light arm at **one fifth**
   of the dark arm: 0.206, 0.205, 0.203 and 0.200 across the four tiers. The same number four times to within 3.2%,
   so the four light arms are written as `dark / 5` rather than four separately derived magic values, and
   `.pantheon/check-elevation.py` re-derives the ratio from the live palettes and fails past 5% drift. That ratio is
   also the measurement that explains the defect the row opened with: on a near-white panel the same α removes five
   times the lightness it removes on a near-black one, which is what a grey smudge *is*.

   **The four tiers, with the old values and the new one, as the row's `Verify:` line asks.** The alphas collapse by
   nearest neighbour **in log space**, because a shadow's alpha is perceived as a ratio and not as a distance — the
   boundaries are geometric means (0.109, 0.230, 0.394), not arithmetic ones (0.12, 0.24, 0.405):

   | token | light | dark | collapsed from | uses |
   | --- | --- | --- | --- | --- |
   | `--shadow-ink-1` | 0.014 | **0.07** | 0.05, 0.06, 0.07, 0.10 | 10 |
   | `--shadow-ink-2` | 0.034 | **0.17** | 0.12, 0.14, 0.15, 0.16, 0.18, 0.20, 0.22 | 47 |
   | `--shadow-ink-3` | 0.062 | **0.31** | 0.24, 0.25, 0.28, 0.30, 0.32, 0.34, 0.35, 0.38 | 69 |
   | `--shadow-ink-4` | 0.100 | **0.50** | 0.40, 0.42, 0.45, 0.50, 0.55, 0.60, 0.66 | 42 |

   No occurrence moves by more than **1.43×** and the occurrence-weighted mean move is **1.154×**. A linear rule
   would drop 0.12, 0.24 and 0.40 a tier — 23 occurrences — and its worst move is **1.71×**, which is the whole
   argument for the geometric boundaries and is held by a test rather than by this paragraph.

   **What was deliberately not swept, and it is the thing a blind sweep would have broken.** Sixty-odd shadows are
   painted in `--red`, `--accent`, `--color-error`, `--color-success` and the cookbook's server tint. Those are
   focus rings and state glows, not elevation, and converting them to a black ink would have turned every focus ring
   into a drop shadow. The 236 distinct **geometries** are also untouched: every site keeps its own offsets and blur,
   and these tokens are the shadow's ink. Collapsing geometry to four whole shadows is the other half of the row and
   it needs eyes, which is a review and not a sweep.

2. **`B1399` — attribution at the route, not a wider liftable set.** `D-2026-10-17-01` §1's remedy was tried and
   reverted. `stream_agent_loop` already builds a `TurnToolAccess` from its `disabled_tools` kwarg, so it accepts a
   pre-built one and `routes/chat_routes.py` withholds its **deliberate** sets `because=WITHHELD_BY_POLICY` and
   only the neutral remainder as `caller`. `LIFTABLE_REASONS` then gains `caller` safely, which restores `#6020`'s
   `pantheon-qwen3` notes clamp. **The risk is exhaustiveness and it is the whole risk**: a deliberate set that the
   route forgets to attribute becomes liftable, which is a privacy control defeated by an omission. So the test is
   not *the clamp works* — it is that **every** contribution to `disabled_tools` in `chat_routes.py` is attributed,
   derived from the source rather than listed, so a sixth restriction added later fails rather than leaking.

3. **`B1404` — a second token for the control boundaries, not one lifted `--border` for all of them.** Of the
   stylesheet's border reads, **139** declaration×selector pairs name an interactive element and **932** are panel
   edges, card outlines, dividers and table rules. WCAG 1.4.11 asks 3:1 of a UI component boundary and does not ask
   it of a decorative edge, so lifting the whole population would change seven eighths of it for a rule that does
   not apply — and would flatten the difference between a text field and a panel edge on 23 palettes, which is what
   `D-2026-08-26-03` protects them from. `P1-09`'s proof says a compliant border exists on every palette by
   construction, so this is fixable rather than blocked, unlike `B15`.

   **This ruling shipped two wrong censuses before the right one, and the correction is the more useful record.**
   The first said 176/785 of 961: inflated 39% because the classifier asked `\b(input|textarea|select|button)\b`
   of the raw selector, and `-` is a word boundary in a regex, so `.chat-input-bar` and `.input-divider` counted as
   text fields. The second said 127/834, measured after that fix but before the sweep, and then counted a different
   unit — the sweep's converted spelling `var(--border-control, var(--border))` *contains* the plain one, so a
   census that greps for `var(--border)` double-counts every read it fixed. The figures above are the third
   measurement and the last one that will be typed anywhere: `_css_border_read_census()` in `check-contrast.py`
   recomputes the split on every CI run and the audit prints it, `_is_control_selector()` is the one place the two
   buckets are told apart (`Law 7` — the two callers disagreed by 39% while they each had their own copy), and
   `test_the_census_is_computed_not_quoted` fails if a three-digit figure reappears in the classifier's docstring.
   A census in prose is a census nobody recomputes; this one was wrong in prose twice in one day.

4. **`P5-13`, `P5-14`, `B394`, `B782` — the sub-pixel floor is fixed by raising the SIZE, and the ladders are
   deliberately not collapsed.** Two separate answers, and `B782`'s own measurement decides the first. **115 glyphs
   paint a stroke under one device pixel**, 102 of them an 11px glyph at stroke 2 — 0.917px. The fix has two
   directions and they are not symmetric: raising the stroke **adds** a width to a population `P5-13` exists to
   shrink, while raising 11 → 12 **removes** a size, clears the floor exactly, and lands on a size the tree already
   uses 146 times. One direction makes the ladder shorter and the other makes it longer, so the floor is fixed by
   size and the stroke widths are not touched. **The ladders themselves stay as they are**, and `B291`'s evidence is
   why: its three 8px chevrons carry `stroke-width: 3.5` *because* 2.5 at that size paints 0.83px, which is correct
   compensation that a flattening pass would destroy — so *"the variation is not uniformly drift"* is a measured
   claim, not a caution, and collapsing 24 widths and 13 strokes onto three and one would delete the compensation
   along with the drift. `P5-14`'s 27 type steps are refused on the same ground plus one of its own: a ramp drawn
   over 1,382 declarations changes the size of text on every screen at once, which is the one change no test can
   verify and no reader can review. What is delivered is the **floor** — a checker that fails a glyph painting under
   one device pixel — and the ladders are left for a sitting with eyes on the screen.

5. **`P11` and `P12` are deferred the way `B1342` was** — closed as deliberate, with the design recorded. Ten open
   rows of OIDC, SCIM, claim-to-role mapping, multi-process sessions and per-user rate limiting, on an install with
   **one account**. `B1342`'s reasoning applies to all of them and is the precedent: building a privilege floor for
   a user who does not exist is speculative work, and leaving the rows open makes them read as a gap in a product
   that is not missing anything a person can use. They are closed with every design answer kept, so nothing has to
   be rediscovered when there is a second account. This is the one of the five that **removes** work rather than
   adding it, and it is the reason the other four could be taken at once.

## D-2026-10-22-01 — agents are hireable by everyone, and the plan's eight calls stand on their recommendations

*The owner, 2026-10-22, on the Claude Doc "Pantheon Agents — the plan" (rev 24): **"Fuckin beautiful — let's roll
into it."** Earlier the same day, in the doc's comment thread on its hiring gate: **"Disagree. All users shall be
able to view the entire agent catalog, and hire any/all agents they desire. This is not intended to be a multi-tennant
SaaS — but an internal infra add-on for companies or somebody's home network."***

1. **The product word is *Agents*.** `CrewMember` stays what it is underneath and is not used by a hire (`P24-04`).
2. **Everyone, any agent.** There is no hiring privilege. A hired agent's tools follow the hirer's own privileges
   through the resolver every privilege uses, and the hire form names what a run will lack.
3. **Effects that leave the install ask by default;** the hirer may set *Allow* on their own hire, recorded on every
   run report. A hirer may only tighten what the manifest declares.
4. **Code and ops agents run with `sudo` off for unattended runs** until `B1428` is settled; a person's own chat
   keeps their setting.
5. **An agent nobody has measured on your model is shown *Not measured*** with *Try it once*, never hidden.
6. **Reference models for proof runs:** gpt-oss-20b and qwen3-coder on LM Studio, plus a hosted model the owner names.
7. **An agent's memory is its own by default** — the hire's notebook — and a hire may opt into the person's memory.
8. **A hire is personal, optionally pinned to a project;** a team pins all its members to one.

Costs: (2) puts every tool decision on the privilege resolver, which already decides chat — so there is nothing new
to keep in step; (8) differs from PandaOS, where every agent belongs to a project, because a Pantheon person's
morning brief is not about any one project.

## D-2026-10-23-01 — *Try it once* is a real run of a trial hire, not a dry run

*The building agent's call under the owner's standing "close the gaps", 2026-10-23, recorded so it can be overruled.*

`P24-13`'s row said *Try it once* "as a dry run". The task engine's dry run (`P8-33`) plans and executes nothing, and
for an agent the plan is the one thing a person already sees on its page — the runbook and its tools. What a person
wants from trying an agent is its report. So *Try it once* makes the hire with status `trial` — every task the
engine's "fires when asked" with **no webhook token**, so no schedule, event or caller starts it — runs its first
task now as *Run now* does, and offers *Hire* (which compiles its real triggers) and *Discard*. The run is a real run
under the hire's effects table: an `ask` effect parks it for a yes (`P24-08`), a `never` is refused, and it counts
against `runs_per_day`. Cost: a trial can act, within its effects table, where a dry run could not; that is what the
table is for, and an agent whose effects all *ask* tries itself one question at a time.

## D-2026-10-24-01 — a hired agent with no way out reads after outside content without asking

*The owner, 2026-10-24, answering the question the evaluation harness raised: **"Reads are free if no way out."***

Building `P24-16` showed that the post-external gate (`FORBIDDEN.md` Part 2) made almost every mail and calendar
agent interactive: Morning Brief reads the calendar — outside content, since invitations come from other people —
and then asked before reading the mail, the notes and the tasks, one *Allow once* each, every morning. The gate
exists to stop injected text turning into a privileged action; its harm needs a way to act outside or to carry data
out.

1. **A hired agent's kit is sealed** when no tool in it — after `never` has taken tools away — has an effect that
   reaches outside the install: `network_egress`, `brokered_network_read` (a search query is data going out),
   `external_side_effect`, `execute_code` (a shell reaches anything), `admin_change`. 70 of the 173 agents are.
2. **In a sealed run after outside content**, an action whose every effect is a read or a write of the person's own
   data runs without the gate's question. The hire's own effects table is asked first and still asks or refuses.
3. **Except what a later run would trust**: a write to memory, skills or scheduled tasks keeps the gate — the
   laundering path `D-2026-10-09-01` gated at the write. Their reads are lifted like any other.
4. **Nothing else moves.** A chat, a plain task, a workflow step and any agent with a way out answer exactly as
   before (asserted per tool, tainted and not).

Cost: a hostile email read by a sealed agent can still steer what it writes into the person's own documents and
drafts — never out of the install, and never into what a later run trusts. The run's report lists every write.

## D-2026-10-24-02 — a hired agent that can read nothing private reads the web after outside content without asking

*The owner, 2026-10-24, on the mirror case the harness found next: **"Yes, if nothing private."***

Topic Watcher only searches and fetches public pages. Once a search result is in its run, each fetch after it asked —
a daily digest that needed a yes every morning — though the run holds nothing of the person's to leak.

1. **A hired agent's kit is blind** when no tool in it can read the person's private data: no `read_private`,
   `read_workspace`, `write_private` or `write_workspace` (a tool that writes notes or documents can also list and read
   them), `execute_code` or `admin_change`. Tools that only create something new and cannot read back —
   `create_document`, `draft_email`, `write_file` — do not count against it. 31 of the 173 agents are blind.
2. **In a blind run after outside content**, an action whose every effect is reading the public web
   (`read_public`, `brokered_network_read`, `network_egress`) runs without the gate's question.
3. **Its writes and sends are untouched**: a blind agent that saves a document after reading the web still asks
   where today's rules ask.

Cost: a page can steer which other public pages a blind agent fetches — it has nothing private to send them.

## D-2026-10-24-03 — a name only the person's network knows: a proxy that runs as them, within the network mode

*The owner, 2026-10-24, choosing the recommended answer to each of `P27-04`'s four questions.*

`P27-04` needs `grafana.lan` to reach `10.0.0.5` for one person's browser and commands. Firefox has no per-name
mapping, the workstation's `/etc/hosts` is shared by every account, and a forwarding proxy run by the daemon (root)
would leave the account's uid behind — on the Ubuntu install the network rules are scoped to the account uid range
(`netrules.ruleset(uids=…)`, `workstation/ubuntu.py`), so root's connections are outside them.

1. **A per-person forwarding proxy, run as that account's own user** — started the way its Firefox is — so every
   connection it makes is the person's to the kernel and to the gate, in the container and on the Ubuntu install
   alike. Firefox reaches it through a PAC file that names the mapped hosts only; commands get it as
   `HTTP_PROXY`/`HTTPS_PROXY` with `NO_PROXY` for everything else. Before any mapping, Pantheon asks whether the
   LAN's own DNS already resolves the name; if it does, nothing is mapped.
2. **Anyone may map names on their own logins, within the workstation's network mode.** The mode is the boundary
   and stays the only one: a mapping to a private address while the mode is *Internet* or *None* is refused in a
   sentence naming the admin's setting. A mapping never widens what the workstation may reach.
3. **A self-signed certificate is pinned on first test.** Testing a mapped HTTPS login shows the certificate's
   fingerprint; on the person's confirmation that exact certificate is trusted for that login's address only, in
   the browser and in commands. A changed certificate is refused until confirmed again.
4. **Tools that are not HTTP get the address itself**: `shell_with_login` adds `$LOGIN_HOST_IP` and `$LOGIN_PORT`, so
   `psql -h "$LOGIN_HOST_IP"` works; no per-command mount namespace (it would need `CAP_SYS_ADMIN`, which the gate's
   design withholds from the workstation's root).

Cost: a raw-TCP tool that only takes a host name, and cannot be given an address, still needs the LAN's DNS.

---

## D-2026-10-25-01 — the assistant may switch itself, with the person's consent each time

*The owner, 2026-10-25, answering `B700`: "self switch is good with user consent."*

`B700` asked which of two remedies closes the self-switch hole — (a) refuse `ui_control set_mode agent`
and `toggle <tool> on` outright, naming the switch so the person flips it themselves, or (b) ask for
confirmation each time. **Decided: (b).** The assistant may propose giving itself more reach — Agent
mode, turning the shell or web on — but each such switch stops and asks, and the person's yes is for
that one switch, not a standing grant.

This is already what the gate does, because the trust-ladder rework after `B700` was filed made
`MORE_REACH` a `FLOOR_STOP_CONDITION` (`src/tool_capabilities.py`): a self-escalation is refused at
**every** rung, in a clean run and a tainted one, and past any "allow for this chat" — the
escalation check sits first in `_ladder_decision_for`, above both the bypass and the untainted early
exit, so neither lets a self-switch through. A harmless `ui_control` call (a theme, opening a panel)
still runs unasked. Covered by `tests/test_the_assistant_cannot_give_itself_more_reach.py`
(`test_it_asks_at_every_rung_in_every_run_and_past_any_blanket_approval`).

Cost: the model cannot turn its own shell on to finish a task without one confirmation, even in a
clean chat the person started. That is the point — the alternative (a) subtracts the capability the
tool advertises, and the owner chose to keep it behind consent rather than remove it.

What reopens it: the owner asking for (a) instead, or for some self-switch to run unasked.

**Extended 2026-10-26 under this ruling (`B897`, `B912`).** Measured: at the default rung in a clean
run `manage_settings` switched on `image_gen_enabled`, `teacher_enabled`, `teacher_tier2_enabled` and
`stt_enabled`, set `allow_model_download` and `metrics_enabled`, and moved destination keys to new
addresses — and the gate asked about none of it. These now ask every time, at every rung, past any
blanket yes (`_settings_escalation` in `src/tool_capabilities.py`, the key tables in
`src/settings_requests.py`, which the executor and the gate both read):

- **Switching on:** `image_gen_enabled`, `teacher_enabled`, `teacher_tier2_enabled`, `stt_enabled`,
  `allow_model_download`, `metrics_enabled`, `searxng_widen_engines`, `agent_lan_reach`, and
  `remote_images` moving up its order (block < ask < proxy).
- **Moving a destination to a new address** (the card shows it): `otlp_endpoint`, `search_url`,
  `search_provider`, `research_search_provider`, `reminder_email_to`, `reminder_ntfy_topic`,
  `netagent_url`, `issue_tracker_url`, `source_url`.
- **`manage_settings enable_tool`** for a tool listed in `disabled_tools` (`B912`): the card names what
  it would free, and nothing moves until the person says yes.

Narrowing, and a call that changes nothing, stay unasked; a settings store that cannot be read asks.
`forge_model_hubs` is left out, because `src/settings.py` already says the agent may set it.

---

## D-2026-10-25-02 — the agent may act on the operator's own networks, and the hard gates loosen for that

*The owner, 2026-10-25, re-evaluating `P16-20`: "Having it able to act and be agentic, so it needs its
'hard gates' loosened a bit. This is authorization for just that. The user and its agents should be
able to task about their network… subnets and all."* Four questions answered with the recommended
option each.

`P16-20` was filed (`D-2026-09-01-03`) as the deferred OS-level boundary — the hard half of `P16-16`'s
named-network scoping, parked because *"we aren't building fort knox, just an orchestration harness."*
The owner now re-scopes it: the harness is for **administering the operator's own networks**, so the
gates that assumed every private address was off-limits are loosened, deliberately and named.

1. **Raw packets in the workstation (`NET_RAW`).** The workstation container may hold `CAP_NET_RAW`,
   so standard network tools (`ping`, `arping`, `arp-scan`, `nmap` SYN/OS probes, `tcpdump`) work for
   root. Settings says plainly that with `NET_RAW` and sudo on, the *Internet only* and *None* network
   modes become advisory for root — a tool writing its own frames steps around the nft rules the same
   way a shell always could. The default mode, *Full*, loses nothing. With sudo off the modes stay
   hard, because raw tools need root.
2. **Server-side fetches reach the LAN and tailnet, not loopback.** `web_fetch` and the paced HTTP
   layer allow `10/8`, `172.16/12`, `192.168/16`, `100.64/10` (Tailscale) and IPv6 ULA (`fc00::/7`),
   so an agent can read a router page or a LAN service's API by URL. Loopback (this machine's own
   ports), link-local and cloud-metadata (`169.254/16`, `fe80::/10`) stay refused — reaching
   Pantheon's own process is a different question (`FORBIDDEN.md` Part 2). Named network scopes
   (`src/networks.py`) still apply on top: a run scoped to one segment is refused the others.
3. **A `network` tool, scoped to the operator's own networks.** The agent gets a first-class tool to
   task about subnets: list this machine's interfaces and the admin's declared networks, discover
   which hosts on one are up, and check which ports a host answers on. It runs in the person's
   workstation. It is paced to be gentle on the network — not to hide from anything, because these
   are the operator's own networks and there is nothing to evade. A sweep is bounded to a `/22`
   (1,024 addresses); larger needs the shell, deliberately. An `untrusted`-trust network
   (`src/networks.py`) can be listed but not swept.
4. **Workstation users get it.** Anyone allowed the workstation (`can_use_workstation`) and their
   agents. An admin can switch the LAN reach off. On a shared install a non-workstation account keeps
   today's limits.

What does **not** move: the auth boundary (`FORBIDDEN.md` Part 2, `D-2026-09-01-01`) — none of this is
about who may log in; loopback stays off-limits to fetches; and nothing here is a default — a fresh
install reaches the LAN for fetches (local-first was always the point) but ships no `NET_RAW` grant an
admin did not enable and no declared networks.

What reopens it: the owner narrowing any of the four, or a shared-install operator wanting the hard
namespace boundary after all (the original `P16-20`, which stays available for that deployment).

## D-2026-10-25-03 — the network tool is "what's around me", nothing more

*The owner, 2026-10-25: "We are not making hacktools or any kind of evasive technology. We are just
trying to reduce noise, ensuring connectivity across the networks… literally just a 'what's around
me' thing although it may not even be necessary."* Asked how to trim it, the owner chose **trim**:
keep the listing, add a single reachability check, remove the rest.

This narrows `D-2026-10-25-02` points 1 and 3; points 2 and 4 stand.

1. **The `network` tool has two actions.** `list` — this machine's interfaces and the person's
   declared networks. `reach` — can the workstation open **one** TCP connection to **one** host on
   **one** port: connected, refused, or no answer, and whether the route went through the gateway
   (the first place to look when two segments can't talk). The range action and the port-list action
   are gone, with their bound (`NET_SCAN_MAX_HOSTS`), pacing profiles, port-name table and the
   `ids_sensitive` network flag that existed only to slow a range action down. The daemon module is
   `workstation/netcheck.py`; `netscan.py` is deleted.
2. **The raw-packet opt-in is withdrawn.** The `workstation_net_raw` setting, its panel switch and the
   `net_raw` health field are removed; the `workstation-netraw.yml` overlay it pointed at had shipped
   empty, so the switch never did anything. The workstation runs without `CAP_NET_RAW` as `P20-06`
   built it — load-bearing for the network modes — and `ping` still works there (`B976`).
3. **Trust is two levels, and both mean something.** `trusted`: Pantheon's own connections on the
   agent's behalf (a page fetch, a `reach`) may go there. `untrusted`: the network is listed, never
   connected to — refused on the server before the call, and in the workstation after a name
   resolves there (the untrusted ranges travel with `reach` as `deny`). The old middle level,
   `limited`, never differed from `trusted` (`B1447`); a saved one reads as `trusted`, and writing it
   is refused with a sentence that says so. Like named-network scoping, this governs Pantheon's own
   connections, not a shell command.

What reopens it: the owner asking for more than a reachability check.

## D-2026-10-25-04 — the audit's open decisions: Python for everyone, defaults are defaults, a backend switch that switches, a machine per person, networks per person

*The owner, 2026-10-25, answering the deep audit's open rows: "In-Browser Python — Let users run.
… Defaults should be defaults. If an admin sets a default, that becomes the platform wide default.
… Network scope allowable by admin — configured per user. Admin has omni-sight."* Asked about the
backend control and `B1428`, the owner chose **a real switch, opt-in** and **a VM where KVM exists**.

1. **Python runs for everyone (`B1474`).** A person without the server shell runs a Python block in
   their own browser (Pyodide, already vendored). An admin keeps the server run. The browser run
   reaches nothing the page could not: no server, no workstation, no files but what the block holds.
2. **An admin's default is the platform's default (`B1479`).** The `share_defaults_with_users` switch
   is retired. Wherever a model is picked for a person who has not picked one — the composer, a
   task, research, naming, the utility model — the admin's Default is used, by one rule in one place
   (`Law 7`). A person's own pick still wins for them. *Cost:* a new account starts on the admin's
   model, which is the intent; the old leak was an admin's *last selection* in the composer
   becoming everyone's, and that stays fixed — the Default is a setting an admin sets, not a click.
3. **The backend control switches the backend, when the operator has given Pantheon the means
   (`B1478`).** With host Docker access on (`docker/host-docker.yml`, the Cookbook's existing
   opt-in), Settings → Workstation starts the chosen local backend (container or VM) and stops the
   other. Without it, the panel shows what is running — as the workstation reports it — and the
   exact `.env` lines and command for each backend. The stored setting that changed only wording is
   retired. *Cost:* the Docker socket is broad control of the host; this adds a second feature that
   uses it, and still only where the operator put it.
4. **A machine per person where the host has KVM (`B1428`, `B1427`).** The VM backend is the
   default where `/dev/kvm` exists: each person's machine is their own, root included, and
   *"no overlaps"* holds with *"root inside that sandbox allowed"*. Each VM gets a share of that
   person's projects folder — one folder, never the root — so what an agent builds there is in
   Pantheon (`B1427`). Without KVM the default is the container with `sudo` off, and the panel says
   that turning `sudo` on lets people read each other's work.
5. **Networks are each person's, and the admin sees them all (`B1475`).** An admin switch turns
   per-person networks on. A person declares their own network endpoints in their workspace and may
   link an endpoint to an item in their own vault, which the agent uses by reference. A run is
   scoped to its owner's networks (and the admin's install-wide ones). The admin sees every
   person's endpoints — names, hosts, ranges, trust — and, for a linked login, **only that one is
   linked**: never the item, its label, its user name or its secret. Untrusted still means never
   connected to (`D-2026-10-25-03`).

What reopens it: the owner changing any one of these.

## D-2026-10-26-01 — seventeen calls from the open-row triage, on their recommendations

*The owner, 2026-10-25, after a six-way triage of every open row sorted 392 of them and found
seventeen that needed a product decision: "Accept all (Recommended)."* Each is ruled as it was
put, with its recommendation:

1. **`B531`** — a privilege-gated route whose privilege store raises **fails closed**: 503, logged
   once; `require_admin` routes and sign-in stay reachable so an operator can recover.
2. **`B692`** — an admin-typed outbound webhook may target private, CGNAT and ULA ranges (n8n,
   Home Assistant), logged; loopback, link-local and cloud metadata stay refused, and the
   DNS-rebinding pin stays.
3. **`B1272`** — a lost admin password is recovered by a script run where the data lives, which
   rewrites one account's hash and revokes its sessions — never an environment variable applied on
   every boot.
4. **`B1270`** — owner-less data from an install that ran without sign-in is claimed by widening
   `scripts/claim_ownerless.py` (tasks, notes, calendar, allow-rules under `__pantheon_local__`, the
   workstation home): an explicit operator act.
5. **`B1191`** — a tool switched off for a person is hidden, its routes refused, and that person's
   background work for it paused with a sentence saying why; nothing is deleted.
6. **`B1195`** — the per-person Gallery switch is *Image generation*; a person's own images stay
   viewable.
7. **`P15-07`** — Kimi Code is sent one honest Pantheon User-Agent, as every other endpoint is
   (`D-2026-10-25-03`: nothing evasive); if the service refuses it, it says so.
8. **`B869`** (with `B868`) — the 286 vendored ECC skills stay out of the model's default
   catalogue; they remain searchable and viewable.
9. **`B1226`** — a failed call to a local or private host does not set the limiter's cooldown;
   public hosts keep it.
10. **`B481`** — a new chat keeps the mode the person was in.
11. **`B451`** — SHIP-LINE § 3 is a CI gate (`check-ship-line.py`); `B455` folds into it.
12. **`B1210`** — both sentence-drafters stay, in the same words, and the task one offers to
    describe a workflow when the work has several steps.
13. **`B390`** — cute's text darkens to `#c9366b`; retrowave's surfaces darken (`#141423`,
    `#111a31`); closes `B15` and `B16`.
14. **`B394`** — only the nine measured stroke outliers move; sizes stay.
15. **`P5-15`** — the empty pinned-tools strip is removed.
16. **`P9-03`** — "Library" wherever a person reads it; stored ids stay; Gallery and Email stay
    their own windows.
17. **`B1207`** — the Source link's tooltip and label are one sentence: *"Source code for this
    Pantheon (AGPL-3.0-or-later). Built on Odysseus."*

The owner also set the order (2026-10-25): *"System and function first, beauty after"* — every
open row before the UI/UX redesign. Items 14–17 are visual and are done in the redesign; item 13
is accessibility and is done now.

What reopens it: the owner changing any one of these.

---

## D-2026-10-29-01 — four calls on the rows that waited for the owner: hires that run what they were allowed, a push that follows the rung, every speech-to-text provider, and a trim that names what it cut

*The owner, 2026-10-29, answering four questions put after the backlog that needed no ruling was
done.* Each is ruled as it was put:

1. **`B1605` — "Hire approval covers it."** A hired agent whose kit both reads the person's data
   and reaches outside stopped at almost every step after its first outside read, so a scheduled
   one could not finish. **Decided:** in a hired agent's run, an action whose every effect the
   hire's own effects table sets to **allow** runs unasked on its schedule even after outside
   content; **ask** still asks; **never** is still refused. This is the third amendment of the
   post-external gate (`FORBIDDEN.md` Part 2, after `D-2026-10-09-01` and `D-2026-10-24-01`/`-02`)
   and it is drawn the way Auto was: what is lifted is *whether a person is asked*, never what is
   validated. Carried over unchanged, because they are not the hire's effects but the install's
   floor: a self-escalation still asks every time (`D-2026-10-25-01`); a write to memory, skills or
   scheduled tasks after outside content keeps the gate, as it did for sealed kits
   (`LAUNDERING_TOOLS`, `D-2026-10-24-01`) — the injected text would otherwise outlive the run and
   reach every later chat; and lifting it is held to the people Auto is held to (`can_auto_approve`),
   so for anyone else a hire behaves as before. Each step run this way is recorded as such on the
   run, and the hire form says in plain words, before the person hires, that an effect set to
   *allow* will run after the agent has read the web. The cost, stated as it was put: a page the
   agent reads can steer what it does with the person's data within what they allowed.
2. **`B1585` — "Change the words."** A git push follows the chat's trust rung like every other
   action; the + menu stops promising that a push asks first. `P25-00`'s walk closes on it.
3. **`B1564` — "Allow for both local + browser. All options available."** Settings → AI Defaults
   gains a speech-to-text card offering every provider: an endpoint the operator runs, local
   Whisper (behind the model-download switch, `B1565`), and the browser's Web Speech API, which
   in Chrome sends the audio to Google — offered with that sentence beside it, where it is chosen.
   An exception to `Law 16` the owner chose with the consequence in front of them, as `B1338`'s
   Auto was.
4. **`B1572` — "Keep 24k, name the cut."** An unproven window keeps the 24,000-character
   attachment allowance (`D-2026-08-26-06`); when the trim then drops memory or RAG context to fit,
   it says which, where the person reads the reply.

What reopens it: the owner changing any one of these — and for (1), any evidence that a page read
by a hire has steered it into an action its person did not mean to allow.

---

## D-2026-10-29-02 — six more calls: an overwrite of what was there is destructive, PDF export on jsPDF's own renderer, CJK legacy text left as measured, docx 9.7.1, Mermaid stays on 11, and shipped JavaScript without its comments

*The owner, 2026-10-29, answering four questions put after the twenty-seventh wave was pushed.*
Each is ruled as it was put:

1. **`B1660` — "Only pre-existing files."** `write_file` onto a path that held a file **before
   the run began** carries `destructive` as well as `write_workspace`, so a hire's
   `destructive: ask`/`never` and Auto's one exception cover it as they cover a shell `mv` over a
   file. A file the same run created and then rewrites is a plain write — an agent iterating on its
   own draft is not asked each pass. What reopens it: a case where "existed before the run" cannot
   be known (then it is destructive, the cautious reading).
2. **`B421` — "Use jsPDF's own html()."** html2pdf.js is replaced by jsPDF 4.2.1's `doc.html()`,
   shipped as three published files — `jspdf` 4.2.1, `html2canvas` 1.4.1 and `DOMPurify` 3.4.17 —
   each byte-identical to its registry tarball and independently bumpable. html2pdf's page-break
   and link plugins go; what Pantheon used of them is rebuilt and measured.
3. **`B1610`, `B1615` — "Accept the trade."** In legacy (non-UTF-8) encodings a short Korean line
   with Hanja and a short spaced Chinese line can each decode cleanly as the other; every rule
   measured fixed one side by breaking the other (`B1610`: ±36 cuts; `B1615`: 392 → 870 wrong). The
   detector stays as it is (50 of 3,017 sweep cuts wrong, none of them UTF-8), and the limit is
   written where the decoder is. No frequency-data dependency is added.
4. **`B424` — take `docx` 9.7.1** with every package its build reveals declared (licence text,
   `CREDITS.md` row, `INVENTORY` entry), so `check-licences.py` rule 7 holds.
5. **`B423` — Mermaid stays on 11.x.** 12.0 changes how every existing diagram looks (ELK and
   `neo` by default), raises the browser floor to Safari 17.4 / ES2024 and adds 2 MB. What reopens
   it: a browser-driven check that renders diagrams and compares them, or an advisory against 11.x.
6. **`B1591` — strip comments from shipped JavaScript at build time** with a real parser (acorn's
   tokenizer, so a regular expression is never read as a comment or a division as a regular
   expression). The repository's source keeps every comment (`Law 1`); the image serves the
   stripped copy. The module count stands under `D-2026-09-14-01`.

Not ruled, and so left open as filed: `B625` (the bombadil spec).

Recorded with §4 by the coordinator, the same kind of choice as `D-2026-09-07-01`: JSZip, inside
docx 9.7.1, offers MIT or GPLv3, and is taken under MIT.

---

## D-2026-10-29-03 — four calls on the twenty-eighth wave's remainders: edits stay writes, an append is not a replacement, the PDF fallback draws every script, and the desktop bundles match the image

*The owner, 2026-10-29, answering four questions put while the twenty-ninth wave's full run was
going.* Each is ruled as it was put:

1. **`B1671` — "No, edits stay writes."** An in-place edit of a file that was there before the run
   (`edit_file`, a patch's *Update File*) is a plain write. Only replacing a whole file
   (`D-2026-10-29-02` §1) and deleting one carry `destructive`.
2. **`B1672` — "Append-only is not destructive."** A write that only adds to the end of a file that
   was there — a shell `>>`, or an append mode — is a plain write, and Receipt Collector appends to
   its ledger instead of rewriting it, so its unattended sweeps finish.
3. **`B1674` — "Inter + a CJK font."** The PDF fallback embeds the UI's own typeface as TrueType
   (Latin, Cyrillic, Greek) and a CJK font (Chinese, Japanese, Korean), roughly 5–10 MB more,
   loaded only when a document needs it. Emoji are not in scope.
4. **`B1666` — "Strip them too."** The desktop bundles (`Pantheon.spec`, `build-macos-app.sh`,
   `build-windows-portable.ps1`) ship JavaScript through the same proven stripper as the image
   (`D-2026-10-29-02` §6).

What reopens it: the owner changing any one of these.

---

## D-2026-10-30-01 — Auto-approve is a risk the person accepts, warned, by one deliberate act

*Amended 2026-11-01 by `D-2026-11-01-02`:* a third subject — a person's own workstation, run as
**Computer Use** — is turned on only the same way: their acceptance of its warning, on record.

*The owner, 2026-10-30, after the sitrep named `B1605`'s cost:* *"Auto-Approve should be
appropriately 'warned' and the user accepting that risk by enabling it (or 'proceed to
auto-approve') — then that's on them."*

**Decided:** every way a step stops being asked about — a chat set to Auto (`D-2026-10-09-01`), and
a hire whose effects run unasked after outside content because its person holds
`can_auto_approve` (`D-2026-10-29-01` §1) — is turned on only by an explicit acceptance after a
warning that names the risk in plain words: a page, file or email the agent reads can steer what
it does next, within everything that is set to run without asking (and, for a hire, including
deleting or overwriting where its *destructive* row is set to allow). The control says what it is
— *Proceed to auto-approve* — and the acceptance is recorded (who, when, for which chat or hire),
so the risk is the person's, knowingly. Turning a gate back on never asks. What this does not
change: who may use Auto (`can_auto_approve`), and what is validated either way.

What reopens it: the owner changing it.

## D-2026-10-31-01 — the workstation's desktop streams live through KasmVNC, inside Pantheon

*The owner, 2026-10-31, after the workstation worked end to end:* *"We need this to be something
the agent can use *AND* the user can watch/take control if need be,"* and then, *"What about
something like KASM?"* Kasm Workspaces itself was advised against (its control plane is a
proprietary product of its own, it would duplicate the per-person desktops the workstation already
makes, and each of its images would still need the daemon for the agent). **Decided by the owner,
17:48, on the card: "KasmVNC inside Pantheon"** — KasmVNC's open-source X server and web client,
shipped by Pantheon, in the container and in the VM alike.

**What it is.** Each person's display is KasmVNC's X server (`Xkasmvnc`) in place of Xvfb: the same
X display to the agent (the protocol's 1280×800, the account's cookie, `xdotool` and screenshots as
before), plus a websocket stream on 127.0.0.1 only. The Workstation window frames KasmVNC's web
client, which draws the screen as it moves; *Take over* and *Hand back* now also change what the
open stream may do, live, at the workstation. The clipboard crosses through the window, both ways.
The screenshot stream stays wherever there is no stream (another architecture, an older
workstation, a native install without the client), and the window says why.

**Calls made here, not by the owner, and why.**

- **Pinned by version and checksum** — KasmVNC 1.5.2, Kasm Technologies' own Ubuntu 24.04
  packages, sha256 per architecture in `workstation/provision.sh`; a mismatch is refused. Server
  GPL-2.0-or-later, in the workstation image; client MPL-2.0 core, in Pantheon's (`CREDITS.md`).
- **The client is Pantheon's, never the workstation's.** The workstation is where agents run as
  root, so script a browser runs under Pantheon's origin never comes from there: Pantheon's image
  unpacks the client from the same pinned package (`dpkg-deb -x`, nothing runs) and serves it under
  `/api/` behind the session, with a policy of its own (framed by Pantheon only, its inline block by
  hash, connections to this origin only). Only the RFB stream comes from the workstation.
- **Two logins per display, in a file the agent cannot rewrite.** `person` (writes only while the
  person holds the screen) and `watch` (an admin watching, never writes), checked by KasmVNC against
  a root-owned 0640 file it re-reads when it changes; their secrets live only in the daemon, which
  adds the login itself. Nothing the browser or Pantheon sends reaches the display but the stream.
- **The relay authenticates for itself.** A websocket passes no HTTP middleware, so the route asks
  what `AuthMiddleware` would: a session cookie (a bearer token is not a person, `B70`) and an
  `Origin` that is this host. Then the same `_watched` door as the frames.
- **No public lookups** (`Law 16`): `-publicIP 127.0.0.1`, or KasmVNC asks Google's STUN servers at
  start; the client's WebRTC is off. KasmVNC's UDP listener binds every interface on the stream's
  port number inside the workstation; the stream itself is loopback-only behind the logins.
- **`websockets` 17.2 is pinned**, the dependency the 2026-09-30 call was waiting on: Uvicorn needs
  it to serve any websocket, and the daemon's stream is opened with its client.

**Not verified here.** The build sandbox refused to run the downloaded KasmVNC binary, so the stream
was tested against a stand-in held to KasmVNC's source (`tests/test_the_workstation_desktop_is_live.py`)
and the real server is covered by the opt-in image tests
(`PANTHEON_WORKSTATION_E2E=1 tests/test_the_workstation_image_is_a_real_ubuntu_machine.py`).

What reopens it: the owner changing it, or the real server not doing what its source says.

*Amended 2026-11-01 by `D-2026-11-01-01`:* Pantheon's image now carries KasmVNC's server as well as
its client, for the browser's own screen where there is no workstation. The client rule above is
unchanged: the page a person's browser runs is still Pantheon's copy, and only an RFB stream comes
from a display.

## D-2026-10-31-02 — the workstation's desktop is XFCE, themed to the cockpit

*The owner, 2026-10-31, 18:50:* *"Is there a way to have a - wee bit better looking VM in use? it
does kinda clash with the over all "modernize" aesthetic -- I accept the hardware use off-sets.. I
have PLENTY of compute here to spare.."* (production: a four-sled cluster, two Xeon Gold 6130 and
256 GB per sled). **Decided by the owner, 18:50, on the card: "XFCE, themed to the cockpit"**, over
staying on JWM with a new theme and over a heavier desktop.

**What it is.** Each person's display runs `xfce4-session` in place of JWM: xfwm4 with Pantheon's
own window frames and its compositor (shadows, the panel's glass), a 40 px panel along the bottom
(the Pantheon menu with a search, Terminal, Firefox, Files, the open windows, the clock), the
cockpit's light field as the wallpaper, xfce4-terminal and Thunar, on dark Adwaita with Papirus
icons, Inter and JetBrains Mono. The agent's tools do not change: the same display, size, cookie,
`xdotool` and screenshots; the skills now name the panel's buttons.

**Calls made here, not by the owner, and why.**

- **The look is drawn from the cockpit's tokens, by a script.** `scripts/make-workstation-theme.py`
  draws the frames (a 30 px title bar of the glass, a lit top edge, rounded top corners, flat
  buttons that light on hover, close in the accent) and the wallpaper from THEMES.dark, mixed in
  OKLab as `static/cockpit.css` mixes them; a test holds the committed files to its output. No grain:
  the desktop is a video stream, and grain is what an encoder cannot compress.
- **Every setting is a file in the skeleton** (`workstation/skel/.config/`), so a new home and
  "Reset to clean" get the look, and nothing is set at run time. A home made before this is given
  the skeleton's `.config` once, as the account, never over a file it has and never through a link
  — without it XFCE's panel opens on a question.
- **Nothing in the desktop can end it or hide it**: the menu has no log out, shut down, lock or
  switch user, the session saves nothing and starts no agents, and the screen saver is off.
- **JWM stays the fallback.** A machine without XFCE (an image built before it, a native host whose
  operator skipped the packages) starts JWM as before.
- **The cost**, measured with apt on Ubuntu 24.04: about 300 MB more in the image, most of it
  Papirus's icons. Start-up on an idle machine: the panel after 0.5 s, the session ready in 0.9 s.

**Verified here:** the real `XDisplay.start` as an unprivileged account on Xvfb (2026-10-31), on a
home made before the change: the settings added, the themed desktop, the panel's buttons where the
skills say, and the damage watch (`B974`) still telling a still screen from a changed one with the
compositor on. **Not verified here:** the same on KasmVNC's server (the build sandbox would not run
it) and in the built images; the opt-in image tests cover both.

What reopens it: the owner changing it, or the look not surviving the stream.

## D-2026-10-31-03 — unanswered, the workstation is on when the stack runs one

*The owner, 2026-10-31, 20:24:* *"Ensure the LLM can actually no shit reach the VM and use the
VM..."* Proved here with Pantheon's own agent loop and tools (only the model scripted) against a
real workstation daemon running XFCE: the agent took a screenshot, was asked once for *Allow for
this task* (the trust rung, by design), opened a terminal from the panel, typed a command, and the
file it wrote was on disk. Two things stood between that and a fresh install, and this entry is the
second (`B1719` is the first: the desktop's procedure now rides with the `computer` tool).

**The gap.** `workstation_enabled` shipped off (`D-2026-09-30-03`: *an admin turns it on*). That
was right while the workstation was an overlay someone chose to start. Since `9687cdf` it is in the
default stack, so a fresh install ran a workstation its agent could not reach until an admin found
the switch.

**Asked on a card, 2026-10-31; recommended *on by default*; built on that answer while the card
waits.** Undoing it is `src/workstation_client.enabled()` returning to the stored value alone; this
entry is updated with the owner's answer.

**What it is.** The setting ships unanswered (`None`), as `workstation_sudo` does. Unanswered means
on when Pantheon's environment carries a workstation address (`PANTHEON_WORKSTATION_URL` or
`PANTHEON_WORKSTATION_VM_URL`, which the compose files set), off when it does not. An admin's on or
off wins, and `null` hands it back to the default. Who may use it is unchanged: the
`can_use_workstation` privilege, on for admins only.

**Calls made here, not by the owner, and why.**

- **The environment, not a stored address, is "the stack runs one".** An admin who typed an
  address in Settings has the switch beside it; the environment is what the stack itself says.
- **An upgraded install keeps its answer.** The settings save path writes every default into
  `settings.json`, so an install that saved Settings while the default was off has `false` stored,
  and that cannot be told from an admin's off. It stays off; the setup notes say to turn it on.
- **Not changed:** an unknown model window still trims a request to 6,000 tokens (`H18`, #4122).
  Measured on the same run: with a model Pantheon cannot size, the trim dropped the skills and
  most of the instructions. Local servers report their window and the common models are in the
  table, so this is noted for the owner rather than reopened.

What reopens it: the owner choosing *keep off* on the card.

## D-2026-11-01-01 — the agent's browser runs on a screen of its own, streamed live

*The owner, 2026-10-31, 23:30, after rebuilding:* *"VM works beautifully. The browser however, has
missed the mark completely. It's supposed to be a literal web-browser that the agent (llm) can
*see* the inside content inside of as well as navigate themselves."* The Browser window showed still
frames of the workstation's Firefox under Pantheon's own address bar and tabs. **Decided by the
owner, 2026-11-01 01:14, on the card: "A live browser of its own"**: a real Firefox on its own
screen, separate from the desktop, streamed live like it, with its own tabs and address bar, which
the person and the agent both use, with or without a workstation.

**What it is.** Each person's browser runs alone on a second display: KasmVNC's X server with no
desktop session and no window manager on it (`workstation/ubuntu.py`, `XDisplay` role "browser",
its own X cookie and its own logins). Firefox starts there, not headless, its window over the whole
screen. The agent drives it through BiDi exactly as before and still sees its screenshots; the
window frames Pantheon's copy of KasmVNC's client on that screen, so the person sees Firefox itself
move and uses it while they hold it. The stream is the desktop's design (`D-2026-10-31-01`, which this amends) one display over: the
daemon's `browser_screen` route (`workstation/protocol.py`), the VM host's forward, Pantheon's
`/api/workstation/browser/websockify` relay, the same `person` login that writes only while the
person holds it. One holder covers both screens. Where there is no workstation, Pantheon's own
browser does the same on Pantheon's own KasmVNC (`src/local_browser.py`).

**Calls made here, not by the owner, and why.**

- **KasmVNC or nothing.** Without KasmVNC the browser's screen does not start (`unavailable`, with
  why) and Firefox runs headless as before; an Xvfb nobody can watch would only cost memory.
- **Pantheon's image carries KasmVNC's server**, the same pinned 1.5.2 release, as Kasm's Debian
  trixie package (Pantheon's base image is Debian; the workstation's packages are Ubuntu's), sha256
  per architecture in `workstation/provision.sh`. It runs as Pantheon's own user and owns its own
  logins file; no root is involved.
- **Firefox's own chrome, not Pantheon's.** Live, the window hides its address bar and tabs: there is
  one browser, and its own bar is the one that matches what it shows. New windows open as tabs, and
  closing the last tab keeps the window, so a page cannot leave the agent without a browser.
- **The agent's tab is the one on the screen.** A person can switch tabs in Firefox; the agent's
  next action is on what is shown (`document.visibilityState`), not on a tab nobody sees.
- **Points are the page's own pixels.** A click is checked against the page's size on the screen,
  and a frame says where the page sits on the screen (`view`), so the agent's hand, outlines, notes
  and *Point at…* land where they would on a frame.
- **Watching costs no pictures.** Live, the window asks `?live=1` (`activity`: what the agent did and
  where the page is, no screenshot), never busy while a person holds it; a note or a pointing takes
  one picture for its crop.

**Not verified here.** The build sandbox may not run the downloaded KasmVNC binary and has no
Firefox, so the screen, the stream and the window were tested against stand-ins held to what each
does (`tests/test_the_browser_is_live_on_a_screen_of_its_own.py`). How Firefox sizes its window
on a display with no window manager is set twice (its `xulstore.json`, then `xdotool`); the owner's
rebuild is the first real run.

What reopens it: the owner changing it, or the real Firefox and KasmVNC not behaving as tested.

## D-2026-11-01-02 — Computer Use: the workstation is a computer the agent uses, and Reset puts back the person's own starting point

*The owner, 2026-11-01, 01:47:* *"So the VM isnt really meeting the mark. The LLM is more-so just kind
of 'SSH'ing into the VM' - my intentions and vision was almost a full blown 'Computer Use' mode for
that VM specifically - with restrictions lifted because its sandboxed and can be reset to zero again
(pre-configured like a golden image)."* **Decided by the owner, 2026-11-01 03:58, on the card:
"Full mode, no asks inside"** — a screen-first agent, a golden-image reset, and no approval cards for
actions inside the workstation once the person accepts a warning; the card said a web page could then
steer it to send project files out, and that anything touching Pantheon itself, memory, skills or
messages still asks.

**Why the agent behaved like SSH (measured on `80513b3c`).** Every `computer` result is outside content
(`EXTERNAL_UNTRUSTED`), so after the first screenshot of every task the first click asked, at every
rung; Auto was the only way round it, and Auto lifts it for everything a chat can do. The `computer`
tool's own description, its line in the tool index and the desktop skill each sent the model to bash
("Not for running commands…", "bash does those"); `computer` was offered only when a request said
"workstation" or "desktop"; and Reset could only give the image's clean start.

**What it is.**

1. **Computer Use** (`B1725`) — the fourth amendment of the post-external gate (`FORBIDDEN.md` Part 2,
   amended in the same commit). With it on, a step that runs **inside** the person's own workstation
   — `computer`; `agent_browser` when the workstation's own browser answers it; the nine shell and file
   tools when they are routed there — runs without a card, after outside content too and whatever the
   rung (`ToolRunSecurityContext._workstation_decision_for`), and is recorded as `workstation_approved`
   on the `tool_start`, the `tool_output` and the persisted `tool_event`. It is on only while the
   person's acceptance of its warning is on record (`D-2026-10-30-01`, which this extends to a third
   subject: `AutoApproveAcceptance.subject = "workstation"`, keyed by the person), turned on from the
   Workstation panel or the screen window — *Turn on Computer Use* / *Keep asking me*, the words the
   server's (`approval_mode.WORKSTATION_WARNING`). Held to the people Auto is held to and who may use
   the workstation (`can_auto_approve` and `can_use_workstation`), asked per run, never for a bearer
   token, never by the agent (`request_is_a_person`; `app_api` refuses `POST /api/workstation…`). An
   admin sees each one in Settings › Users › Auto-approve and can turn it off.
2. **Screen-first** — with Computer Use on, `computer` is offered on every turn however the request is
   worded, and the prompt carries a look–act–look procedure (`agent_loop.COMPUTER_USE_RULES`) written
   for small local models (the owner tested with a 12B). The tool's words, its index line and the
   desktop skill (1.2.0) now say to use the screen for anything a person does at a computer, and
   bash for commands and files because it is quicker — not *instead*.
3. **A starting point** (`B1733`) — the person sets their workstation up and saves it; Reset then
   puts that back instead of the image's clean start (`protocol.ROUTES["starting_point"]`, `save` /
   `forget` / `status`). Kept by the daemon, root's, beside the homes and never in one. On the
   container backend it is the home (caches and a running program's locks left out, links kept as
   links); on the VM backend it is the machine's whole disk, copied with the machine powered off and
   started again after, and the image it was made from is kept while it is.

**Calls made here, not by the owner, and why.**

- **A command that deletes or overwrites still asks** — Auto's one exception (`B1341` /
  `D-2026-10-17-01`: *"Auto runs everything without asking, except what cannot be undone"*) kept inside
  the workstation, because the person's projects folder is shared into it (`B1424`) and Reset does not
  bring a file deleted there back. The warning says so. One line to drop if the owner wants it gone
  (`_is_destructive_call` in `_workstation_decision_for`).
- **What is not the workstation's keeps the gate**: `network` (its `reach` is the person's own network
  beyond the workstation), `shell_with_login`, `git` and `api_call` (each carries a login or a
  connection of the person's out of Pantheon), and every Pantheon tool. A vault login set to ask and a
  hire's *ask* and *never* answer before the lift, and a self-escalation or an unclassifiable action
  is never lifted.
- **Cleared for the workstation, run there or not at all.** A step the lift cleared carries that to the
  dispatcher, which refuses to run it anywhere else (`tool_execution.WORKSTATION_ONLY_SENTENCE`): a
  workstation that stopped answering between the gate and the run never turns it into a step on
  Pantheon's own machine that nobody was asked about.
- **The container's starting point is the home.** What the agent installs system-wide with `sudo`
  stays until the workstation container is made again; the window says so. The VM's is the whole
  machine. A full system snapshot of a container from inside it is not possible without Docker on the
  host, which Pantheon does not assume.

**Not verified here.** The gate, the routes, the acceptance, the panel and the container starting point
are driven against the real code and a real daemon on a port
(`tests/test_the_workstation_is_a_computer_the_agent_uses.py`); the VM disk copy and the reboot after
it are tested with stand-ins, and whether a 12B model drives the screen well is the owner's test.

What reopens it: the owner changing it — the destructive exception above is the first thing to ask.


## D-2026-11-01-03 — spoken replies: Kokoro for everyone, Chatterbox on a GPU, and each person's own Conversation switch

*Written 2026-11-01, after `tests/test_one_name_per_thing.py` refused the switch's name on `dev`. The calls were made
at 02:18 and 02:34 the same day and were recorded only in the tracker (`B1728`–`B1730`) and `CHANGELOG.md`, so the
one-name rule (`D-2026-10-03-01` §3, which retired "conversation" for a chat) had no record that the owner had given
the word to something that is not one.*

*The owner, 2026-11-01, 01:43:* *"Need something for realistic voice synthesis for the LLM's response back to the
user (toggleable). What are our options that are free?"* **Decided by the owner, 02:18, on the card: "Kokoro, plus
Chatterbox for a GPU"**, and at 02:34, of the switch the plan had called *Speak replies aloud*: *"This should be a
"Conversation" switch not speak replies aloud - we make it personal-able"*.

**What it is.**

1. **Kokoro for everyone** (`B1728`). Kokoro-82M (Apache-2.0) runs on the processor, in the ONNX Runtime and
   espeak-ng that Piper already brings, from two files the image carries (about 350 MB, checked against their
   hashes); without them it is fetched once from the `kokoro-onnx` release on GitHub, and only with *Download models
   from the internet* on (`Law 16`).
2. **Chatterbox Turbo on an NVIDIA GPU** (`B1729`), in a container of its own (`voice/chatterbox/`) that the NVIDIA
   overlay starts with `COMPOSE_PROFILES=chatterbox`. Its weights are fetched while the image is built, and it runs
   offline after that.
3. **Conversation, each person's own** (`B1730`). The switch is called **Conversation**: the agent says each reply
   out loud while it writes it, in the voice and at the speed that person chose, kept with their account (the
   `conversation` and `conversation_voice` preferences). It is the composer's speech-bubble chip and Settings →
   Conversation, one switch. Turning it on changes nobody else's Pantheon.
4. **"Conversation" is that switch's name, not a word for a chat.** `D-2026-10-03-01` §3 stands: a chat is a chat.
   `SWITCH_NAME` in `tests/test_one_name_per_thing.py` sets the capitalised name aside where it is plainly the
   switch, and every other "conversation" a person reads still fails there.

**Calls made here, not by the owner, and why.**

- **The server's voice is *Automatic* as shipped**: Chatterbox while it answers, else Kokoro, else Piper. It was
  *None* until an admin chose one, so a fresh install's voice chat answered in silence. A settings file holding only
  the old default reads as *Automatic*; an admin who chose *None* or a voice keeps it. It is in `CHANGELOG.md` under
  "Changed — read this before upgrading".
- **Where the name is set aside, and nowhere else**: its state (*Conversation on*, *off*), the control (*the
  Conversation chip*, *switch*), the chip's tooltip (*Conversation: the agent says…*) and the door to its tab
  (*Settings → Conversation*), case-sensitively. A wider carve-out (any capitalised "Conversation") would let
  "Delete Conversation" back in, which is what §3 was for.

**What it costs.** The image is about 350 MB larger (`INSTALL_VOICE=false` or `BAKE_MODELS=false` leaves Kokoro out).
An install that never chose a voice now speaks in a voice chat. And the one-name rule has one exception that the
owner gave, which nobody should read as a licence for a chat.

**Not verified here.** Kokoro and the switch were driven in Chromium against the real `app.py` and the real
model. The Chatterbox image has not been built or run (no GPU, and this sandbox could not reach Hugging
Face), and the Turbo weights' licence was not re-read at its source. The owner's own test is the one left.

What reopens it: the owner renaming the switch (then `SWITCH_NAME` comes out, and
`test_the_switch_name_is_still_the_switch` fails the day no phrase uses the name), or choosing other voices.

## D-2026-11-01-04 — screen grounding: every screenshot carries numbered marks, and the agent clicks a number

*The owner, 2026-11-01, 09:02, on the frontier game plan:* *"Let's form a game plan for these. All of these are great
add-ons and road map items. Those top 3 you selected should be first up because that's really good."* **Decided by the
owner, 09:07, on the card: "Start Phase 1 now"** — Phase 1 being screen grounding (`G1`–`G4`), the first of the three.

**What it is.**

1. **Marks, best source first.** A page in the agent's browser is numbered by its own elements, the numbers `read`
   gives (`G1`). The desktop is numbered from its accessibility tree, which the apps fill in themselves (`G2`,
   `ROUTES["marks"]`, read as the account). What neither describes is read off the picture (`G3`).
2. **What the model gets** (`G4`): the screenshot with the marks drawn on it, and their list in words with each mark's
   role, name and middle point. `computer` takes `"mark": N` (and `to_mark` for a drag) wherever it takes a point,
   and `type` with a mark clicks that field first. A number is looked up in the marks of the last screenshot *that
   person's* agent was shown, and refused, with nothing sent, when it is not on it.
3. **Measured on the owner's model.** `scripts/grounding_eval.py` runs five scripted tasks (three in the desktop's
   apps, one on a page in the desktop's Firefox, one in the agent browser) with marks off and then on, judged by what
   the workstation holds afterwards, and reports both rates.

**Calls made here, not by the owner, and why.**

- **No neural detector.** The plan named OmniParser. Its detector is YOLO weights that need Torch, which Pantheon's
  image does not carry and would grow by gigabytes; the fallback is Tesseract for text (its English model is the
  Debian package's own, nothing is fetched, `Law 16`) and NumPy for compact, edge-dense shapes on a quiet ground.
  It is labelled *seen* in the list so the model knows those marks are guesses. A real detector can replace
  `screen_marks.seen` without touching anything else.
- **The tree is read on demand, not kept.** One walk per screenshot (about 50–200 ms on the desktop measured here),
  as the account, by a reader fed on stdin, so nothing the agent runs can change what the daemon executes.
- **Marks are on by default** while Computer Use is offered; `screen_marks.ENABLED` is the switch, used by the
  evaluation's "before" pass. There is no per-person setting yet.
- **Every app the desktop starts is asked to describe itself** (`GNOME_ACCESSIBILITY=1`, `QT_ACCESSIBILITY=1`), so
  Firefox on the desktop exposes the page it shows. It costs those apps a little memory and start-up time.

**What it costs.** Each `computer` screenshot takes up to about a second longer (the tree, then Tesseract). The
workstation image gains the accessibility bus and PyGObject (a few MB); Pantheon's image gains Tesseract (about
30 MB). The boxes cover a little of the picture they mark.

**Not verified here.** Driven against the real daemon, the real XFCE with Pantheon's skeleton and real AT-SPI (a
mark opened the Terminal and a mark typed into it), and the evaluation end to end with a scripted model. This
sandbox has no Firefox, no KasmVNC, no VM and no model of the owner's: `G1` live, the desktop Firefox's tree and both
success rates are the owner's to run.

What reopens it: the before/after showing marks do not help the owner's model, or a detector worth its weight.


## D-2026-11-02-01 — the workstation's other systems are general-purpose: Debian, Fedora and Rocky Linux

*The owner, 2026-11-02, 06:49:* *"I think that would be a worthwhile addition.. Considering I have custom fine-tune
LLM's built around full-suite security ops.. (Purple Teaming, aka Red and Blue team experts)."* Then, 17:29, on the
Kali and Parrot build: *"We can leave this as a private security driven branch... I don't feel like releasing llm
automated hack-tools is the move to the public.. lol. Still cool that we can offer more. Replace kali and parrot with
other Linux forms or other os's of great value."*

**What it is.** Beside Ubuntu 24.04 (`B1747`): Debian 13, Fedora 44 and Rocky Linux 9, each a container in its own
compose profile behind the same network gate, each person's own pick in Settings → Workstation → System. Kali and
Parrot, with their toolsets, are kept on the branch `security/kali-parrot-workstations`, not shipped.

**Calls made here, not by the owner, and why.**

- **Fedora** for the current, developer-first desktop; **Rocky Linux 9** for the RHEL 9 family most servers run.
- **Not openSUSE Leap 15**: its Python is 3.6 and the daemon needs 3.8. **Not Alpine or Arch**: KasmVNC builds no
  package for either, so their desktop would be pictures only.
- **Fedora takes KasmVNC's EL9 build**, the nearest Kasm makes; if it will not install, the build says so and the
  desktop is shown as pictures (Xvfb). Rocky's must install, or the build stops.
- **tini and KasmVNC are fetched by pinned sha256** on Fedora and Rocky (neither ships tini-static); Firefox is each
  system's own rpm.

**Not verified here.** This sandbox reaches no Debian, Fedora or Rocky package mirror, so only the Ubuntu image was
built. Windows stays scoped, not built (it needs the KVM VM backend and a licence).

What reopens it: a system the owner wants that KasmVNC builds for, or the owner shipping the security systems.

## D-2026-11-08-01 — generic Android for every Mobile Emulator profile

The owner chose generic Android for every device profile now. OEM-specific
software is a future possibility only if technically feasible, legally obtainable,
and legally distributable in an open-source project. It does not block the current
uplift. Device names identify approximate hardware profiles and drawings, not
retail device identity or OEM firmware. Google's SDK components remain separately
licensed downloads; Pantheon's source licence does not relicense them.

The Mobile Emulator is a Workspace surface alongside Documents, Workstation and
Browser, using the same persistent device and person/agent control boundary as
the Workbench's Devices room. Android should cold boot visibly and retain apps
and settings. A browser fallback stays available but must persistently say that
it is a web-only browser preview and why Android is unavailable. Rotation and
fold/unfold animate acknowledged device actions, with reduced motion respected.

Cost accepted: cold boot is slower than restoring a snapshot; scrcpy may attach
after the first Android boot frames; profiles and fold regions approximate
hardware rather than reproduce OEM mechanics, firmware, cameras or certification.
Actual Android/KVM acceptance remains necessary before calling runtime fidelity
verified. Future OEM work requires both a compatible executable image and a
review of the actual acquisition, use and redistribution rights.

**Delivery clarification, 2026-11-08.** The owner explicitly instructed this
uplift to be pushed to `dev`, confirming that `dev` is the dedicated test-only
branch and is not intended for production. Direct delivery to `dev` is authorized
so the owner can pull it and create a local Docker instance for acceptance testing.
This authorizes no update to `main` or deployment to the live Arcane instance.

*Superseded 2026-12-27 by `D-2026-12-27-30`: a change reaches `dev` by pull request only.*

## D-2026-11-08-02 - Android isolation, explicit preview and selected file transfer

The owner rejected the browser-with-a-device-overlay experience and required
actual Android with optional Google Play, selected file transfer, and mandatory
per-user isolation including adversarial checks. This supersedes automatic browser
fallback in D-2026-11-08-01. Preview survives as an explicit web-only action;
Android start refuses its actual blocker and never launches Firefox.

Use the existing per-user VM backend as the boundary. Do not weaken sudo or treat
separate shared-loopback ports as isolation. The authenticated daemon is the only
forwarded guest service; Android ports and storage stay inside the user's VM.
Host KVM, guest KVM and sufficient memory are prerequisites. Nested accelerated
Android is experimental and outside Google's supported host configurations, so
a real host acceptance is required; a fixture does not establish runtime fidelity.
The client also requires the operator-configured VM role and matching endpoint,
outside workstation root, rather than trusting a shared daemon's self-description.
Old daemons without boundary metadata are refused; Stop stays available. The
current Android installer travels with guest code on its read-only app disk so
existing device disks do not need resetting to receive installer updates.

Google Play is an explicit SDK developer-image selection under Google's separate
terms, not open-source AOSP, an OEM system, certification or a redistribution grant.
No SDK license is accepted by an agent. An incompatible image gets separate AVD
data; existing data is never silently migrated or wiped. File transfer accepts
only selected bytes or an owned document's current text, into a fixed Android
Downloads root with bounded staging and checksum confirmation. It is not a host
mount or network tether. The owner alone controls live deployments.

## D-2026-11-09-01 - bounded preview startup; native Windows investigation

The current Cybertooth Docker/WSL path has no usable KVM despite enabled firmware
virtualization and Windows hypervisor. Keep the isolation/outer-TCG refusal. A
completed Ubuntu base-image build is not evidence that a user's Android device
booted. The reported preview hang exposed an independently reproducible defect:
blocking stdout.readline exceeded its nominal deadline while preview startup held
the phone lock. No live-stack trace established this as the sole cause.

Use one bounded-output reader per captured Firefox process and cancellable port
polling. The preview's worker owns its display through startup and teardown;
requests detach/cancel without waiting on that worker. A replacement must wait for
old ownership to end. Browser preview remains explicitly web-only.

The initial read-only native WHP capability query succeeded. The Android SDK was
absent in checked locations at that stage. The later authorized SDK installation
and actual WHPX guest results are recorded in `D-2026-11-09-02` and `-03`.
Native Windows WHPX is the proposed local development
direction, with an independently trusted device broker, owner-scoped storage and
host-enforced port protection. Reuse the existing phone protocol rather than add
an unused provider flag or weaken its Linux VM gate. A separate authorized Linux
KVM host is the alternative; Cuttlefish still needs KVM. See setup.md's Mobile
Emulator section for primary sources, proposed interface and acceptance criteria.

Agent operation reuses the external owner-bound phone controls; it does not need
a custom Android build or an MCP service inside the guest. A native adapter must
keep raw ADB/console/shell private, preserve user takeover and auditable actions,
and mediate only authorized display, input and selected-transfer operations. The
owner supports an optional internal companion APK with no Play Store listing,
after real boot/isolation/transfer acceptance. It needs authenticated owner/device
pairing, explicit permissions/consent, restricted networking and signed/verified
install/update. Guest loopback is not host loopback. A companion or custom AOSP
service cannot bypass Android permissions, and needs privacy/licensing review.
Neither is implemented here and neither blocks the basic Android milestone.

No proprietary vendor emulator code/images are copied into Pantheon, and no
Windows feature is disabled. This investigation accepted no SDK licence; the
subsequent explicitly authorized SDK test did (`D-2026-11-09-02`). Native broker
integration and two-user isolation must pass before enabling that provider or
claiming the full Android experience complete. Arcane remains owner-operated only.

## D-2026-11-09-02 - authorized native SDK test and profile-credential boundary

The owner explicitly authorized the isolated official SDK installation and SDK
licence acceptance after the package list, sizes, destination and licence-date
discrepancy were disclosed. The exact package agreement (`android-sdk-license`,
January 16, 2019) was shown before acceptance; its development/redistribution/OSS
clauses match the disclosed public 2026 agreement. This authorization covers the
three pinned test packages, not unrelated licences or broader distribution rights.
No Windows feature or restart is authorized by it without separate per-action
approval. Arcane remains exclusively owner-operated.

Actual native SDK diagnostics now report usable WHPX, with no host change. That
supersedes treating the disabled optional-feature inventory as a definitive native
blocker. The fresh manual AVD was recognized; subsequent actual Android boot and
acceptance results are in `D-2026-11-09-03`.

The earlier workspace-only file plan omitted native Windows profile credentials:
the console token and ADB's default private/public keys use the actual Windows
profile despite the SDK directory environment variables. Source review found this
before boot; only existence was checked. Existing ADB keys were present, the
console token absent. Boot was paused until the owner explicitly authorized token
creation and read-only use of those existing keys. That approval has now been
used, with the keys unchanged and token protected; it authorizes no persistent
debugging-consent click, unrelated credential operation or Windows security
change. Disable USB, emulator scanning and mDNS in any test ADB server and target
only the owned AVD. Ports alone never establish tenant isolation.

## D-2026-11-09-03 - native Android proof; review results before integration

The owner requested continued validation and review of the results before
Pantheon implementation. Keep the native test outside the product; do not ship
an unwired host flag or relabel it as the Linux VM backend. Existing test-only
dev delivery authorization remains, while main and Arcane stay untouched.

Actual native SDK guests now boot Android on WHPX without any Windows feature,
security-policy or restart action. The completed scoped checks and remaining
failures are recorded once in `docs/setup.md` under Native acceptance results.
These are real runtime checks, distinct from earlier mocked UI and TCG VM tests.
An independently reviewed harness required fresh transfer bytes/destination,
pre-push persistence readback and measured zero-process cleanup before reporting
those checks as passed. Earlier failures remain in the local evidence.

The proposed multi-user boundary failed its controlled probe: an Android guest
reached the host ADB smart server and executed a generated-marker command on
that same test device without authenticating to the host server. `restrict=on`,
different ports and Windows Jobs cannot be claimed as isolation on this setup.
This did not test another person's account or bypass the shipping Linux VM
guard. A native broker must keep raw control endpoints inaccessible from tenant
guests and expose authenticated owner-bound operations instead. Two actual
Android tenants, including hostile Android/Linux guest-root access, must verify
that boundary before personal account use. No such broker is implemented yet.

Use feasible generic Android phone/tablet configurations; Pixel is a starting
profile, not the product's boundary. Hardware profiles do not supply OEM firmware
or retail identity. The fold sensor works, but native cover-display geometry and
input alignment still need acceptance. The agent QA use case requires scoped
APK install/launch and the same device used by the person, without generic host
shell or blanket file mounts. No user APK or Google account was used in this
test. iOS is a separate future investigation. The existing internal-companion
proposal remains optional after the basic runtime and isolation milestone.

Retain power, volume up/down, Back, Home, Recents, rotation and applicable folding
in the eventual mobile controls. Process off/cold boot and the physical Power
key's sleep/wake are distinct operations. A separate extended-controls window
is unnecessary; zoom and a person's screenshot button are secondary, while
agent screenshot capture remains essential. Preserve takeover and auditable
actions when the native stream is wired. SDK/GMS licensing and redistribution
remain separate from AOSP component rights and this authorized developer test.

## D-2026-11-09-04 - validate native ADB mitigations before product integration

The owner authorized further controlled investigation of the demonstrated
guest-to-host ADB exposure while keeping Pantheon implementation paused. The
adversary is a different user's Android app/guest or agent-controlled workstation
trying to reach another device's control plane, files or account session. Testing
only the owned disposable guest avoids targeting anyone else's device; it does
not establish that cross-owner boundary.

The real-runtime follow-up and its evidence live in `docs/setup.md`, under
Guest-to-host ADB follow-up. The separate restricted-network and direct-
authentication prototypes justify continuing the design, not shipping a native
provider or claiming personal-account readiness. Their combination, the remaining
SDK control surfaces, usable online networking and actual cross-owner/root tests
are still open. The intermittent prototype Downloads-write failure also remains
unresolved. Keep the existing Linux VM/KVM guards and do not add an unwired flag,
second phone scaffold or silent browser substitution.

The proposed boundary is a trusted owner-bound broker outside tenant-controlled
workstations, private Android guest/data per owner, independent device keys and
an authenticated stream/control/selected-byte interface. Tenants must not reach
an unauthenticated host ADB smart server. The broker must verify its target before
signing ADB challenges and protect console, gRPC and Netsim endpoints as well as
ADB. A shared personal-profile key, different ports, a Windows Job or emulator
network options alone are insufficient. Test real owners against each other's
ports, storage, credentials and account sessions, including Android/Linux root,
before enabling personal sign-in.

Prefer direct authenticated device control with no SDK smart server. Place
Android application networking behind an operator-controlled boundary that
denies access to the broker and SDK management endpoints from Android and
workstation guests while permitting configured application traffic. The
restricted marker-only test is not that online network. Validate the combined
design before selecting any specific host enforcement changes.

Cost accepted: this leaves native Pantheon delivery paused while a workable
boundary and transfer reliability are established. The validated probes remain
outside the product and require later integration rather than a quick flag flip.
The app-local experiments changed no Windows security/network settings. Any
specific future host-policy, service-identity or network change still needs its
own action-time approval; none is requested or inferred by this decision. The
existing authorization covers documentation delivery to test-only dev, never
main or Arcane.

## D-2026-11-09-05 - continue native implementation with independent device trust

The owner subsequently lifted the implementation pause and requested continued
work toward a fully usable Android phone/tablet inside Pantheon. This supersedes
the pause in D-2026-11-09-03/-04, not their security or runtime acceptance gates.
Continue on an isolated development branch and deliver verified slices to dev;
main and Arcane remain outside scope. The native provider is still unimplemented.

The new runtime evidence and its limits are recorded once in `docs/setup.md`,
under Native runtime continuation. In particular, a CLI flag is not a Netsim
security boundary. A trial with no daemon launched still booted Android and
supported a deliberately narrow network relay; it does not establish complete
Internet usability or lifetime absence of additional listeners. The source and
observed credential gates support continuing the design without weakening the
existing Linux VM backend or changing Windows network policy.

Use independent device credentials and private persistent data for the proposed
trusted native worker. Published SDK source supports private emulator-home key
files, but its actual guest bootstrap must be tested on the installed image.
Prepared config-only test artifacts do not create access. Generating the new
keys and bootstrapping persistent debugging trust in fresh AVDs requires specific
approval; the old read-only personal-key permission does not cover it. Approval
is requested for the new proof-directory ACL and two fresh devices only, with
no rekeying of existing data or additional SDK terms.

Cost accepted: native integration and personal-account readiness remain
unverified while that prerequisite and the real owner/root/stream/transfer gates
are open. The worker must expose the existing phone operations through a
separately configured authenticated endpoint, never raw SDK control or generic
host shell. Phone readiness and takeover must reach that same worker without
booting a Linux desktop or sending it sudo/network configuration. Any native
stream format and its trusted Pantheon renderer must land together. Keep APK QA,
normal application networking and fold/cover touch geometry explicit acceptance
items rather than treating a home-screen capture as completion.

## D-2026-11-09-06 - harden the existing selected-file path while trust approval is pending

The owner authorized independent transfer work while considering new-device key
approval. Inspection confirmed that the Linux VM path already uses official SDK
sync via adb push and remote SHA-256 verification. Keep that transport and the
VM/KVM, document ownership, byte/name limits and holder gates. Do not add a second
copy mechanism or publish an unwired native transfer module.

The implemented readiness, target, integrity, budget and cleanup rules are
recorded in `docs/setup.md`, under Transfer hardening. Positive preflight signals
do not prove Downloads writability; an unknown external Android CE property is
not parsed as a Pantheon flag or treated as a general unlock attestation. The
copy result and an exact path-bound digest remain mandatory.

Cost accepted: lock admission and ADB work are bounded rather than waiting or
retrying a write indefinitely. A slow operation can refuse with a structured
error; blocking local filesystem calls remain synchronous. Android cleanup can
remain unconfirmed when the device disappears or changes, and a private staging
cleanup failure must not become a success response or hide the primary fault.
The independently reviewed hermetic tests do not replace real Android acceptance
or explain the prior native EPERM observations. The native proof/credential
proposal remains unchanged and unapproved; dev delivery is authorized, with main
and Arcane untouched.

## D-2026-11-09-07 - portable device runtime, independent of the workstation

The owner requested a system-agnostic design: the whole platform should run on
Windows, Linux and Apple hardware, and Android should own a dedicated VM whose
system image follows the requested device and edition. The current desktop
backend is not a device-runtime selector. On the local Apple Silicon Docker
installation, `/dev/kvm` can be a device node while opening it returns ENODEV;
the shared-container fallback cannot execute isolated Android. Changing the
desktop backend to an x86 Linux VM still leaves nested acceleration unavailable.

Use one device controller and wire contract across host providers. Pantheon's
web/API services can stay containerized. A trusted device worker runs where the
hypervisor and emulator are available, locally by default; a configured remote
worker implements the same contract. It owns Android VMs and never bootstraps a
Linux desktop, pushes workstation sudo/network policy, or inherits a desktop's
power, reset or image lifecycle.

The native provider uses the Android Emulator as the dedicated VM, with host
adapters for Hypervisor.Framework on macOS, Windows Hypervisor Platform on
Windows, and KVM on Linux. Determine OS, CPU, emulator package, image ABI and
usable acceleration from capabilities and `emulator -accel-check`, rather than
equating an OS name or device node with readiness. Keep the provider interface
open to other local hypervisors and software emulation where an actual runtime
supports it. Unsupported CPU/package combinations and insufficient resources
must have an explicit capability result, never a disguised browser preview.
Google's current package catalogue does not provide the same emulator package
for every OS/CPU combination; this design is not a claim of universal runtime
acceptance. See the official [acceleration guide](https://developer.android.com/studio/run/emulator-acceleration),
[installation requirements](https://developer.android.com/studio/install), and
[SDK package catalogue](https://dl.google.com/android/repository/repository2-3.xml).

Desired device/edition and its revision are persisted by the owner-bound
controller before boot is attempted. Status returns that choice while stopped,
unavailable or installing. Active VM identity and active image are separate
facts, so a failed start never rewrites the selector to a default. Each owner
has one active Android VM; incompatible API/variant/ABI images use distinct
persistent userdata slots, as `AccountPhone._avd_slot` already does. Switching
images is a serialized stop/flush/select/boot operation; late results from an
older revision cannot replace a newer choice or its stream. Re-selecting an
image restores its own data. The SDK image cache may evict downloaded system
images under disk pressure, but never the desired choice or private userdata.

Readiness, person controls, takeover/hand-back, agent `computer` calls, stream,
APK QA and selected-file transfer all resolve the same device worker and owner.
The existing catalogue, bounds, button names, AVD configuration and transfer
integrity rules remain authoritative. A native worker exposes only typed device
operations, without generic host shell, raw SDK management or host-folder mounts.
Ship its trusted stream renderer and input path with its provider; screenshots
alone do not replace a usable interactive display.

The trust boundary from -03 through -06 remains: independent private device
credentials, direct authenticated device control, target verification before
signing challenges, protected console/gRPC/Netsim endpoints, and Android/workstation
guests kept away from the control plane while application networking works.
Different localhost ports and an SDK smart server are not tenant isolation.
SDK/image licence acceptance is a person's action before installation; neither
an agent nor an image-selection request accepts it. Package installation uses
the official host/ABI-specific archives with checked sizes and checksums and
has no unrequested background update check.

Acceptance requires independent phone routing while the desktop is off; saved
selection across failed boots and controller restart; real image switching and
userdata preservation; person/agent input on the same VM and coordinates;
bounded selected transfer with readback; application networking; process cleanup;
and two-owner control/storage isolation including guest root. Platform adapter
unit tests establish selection logic, not real hypervisor or Android acceptance.
The current local change fixes the offline image-preference save and workspace
layout. The portable native provider and its real-runtime acceptance are still
tracked as open in B2106; this decision does not label them implemented.

The local Mac continuation has demonstrated the radio transport to investigate:
one owner-specific Netsim in a read-only, network-none Docker container, with no
published raw SDK ports. A fresh owner-specific credential admits only the fixed
radio CONNECT target at a trusted host relay; the relay reaches Netsim through
Docker's local exec transport. The installed SDK's `grpc_proxy` supports this
authentication, and real Android Bluetooth reached ON. Independent radio
credentials rejected cross-owner workstation-root attempts. These are disposable
proofs outside product source, not a production worker or complete isolation
acceptance. The relay must bound unauthenticated concurrency and total header
time, preserve cleanup after failed startup/log capture, and never expose the
Docker API or its own credential to a guest. Rooted Goldfish TCP/Unix-pipe probes
against disposable markers, all SDK control endpoints and two real guests still
precede integration. Normal Slirp application networking does not intrinsically
require a custom VPN: reachable management ports must be independently
authenticated or genuinely private, as the existing VM policy already requires.

The standard Google APIs ARM35 image falsified a further native assumption:
its default ADB listener answered CNXN without an AUTH challenge. The private
client refuses that state before signing or executing a command. Boot-property
switches did not make it authenticated. A separately derived boot-policy
ramdisk is being tested while preserving the original SDK files; no such
policy is accepted until authentication is observed from boot and after a
root-daemon restart, with real distinct-key rejection and trusted controls.
Keep this native-only refusal; the existing Linux VM's outer isolation is
unchanged. Image cache eviction under the owner's disk budget never removes
private userdata or its pinned restore package record.


**D-2026-11-09-07 continuation: native device integration.** The dedicated host now reuses AccountPhone's catalogue, validation, transfer and marks; an allowlisted phone-only worker exposes no host shell/files. App-side desired choice is separate from active VM state, and phone takeover is independent of desktop takeover. Choice synchronization is serialized; an agent must pass the worker's atomic holder check before changing saved intent. Native phone calls do not inherit a desktop Computer Use acceptance. Cold-boot tests cover a Python-decoded, concatenated SDK ramdisk with only an appended ADB-auth policy; the original SDK files stay unchanged. The verified SDK vendor's engineering public key is trusted along with its OS code; this is cross-owner isolation under vendor trust, not exclusive-owner authorization.

The SDK transparent HTTP proxy was rejected as the network boundary because its setup/fallback can permit direct connections. WiFiPacketStream instead carries packets to this VM's private Docker Netsim service. The existing netrules Internet policy applies before Netsim drops all Linux capabilities and runs as UID501; its private loopback remains available for Slirp's signal pipe. No raw Netsim port is published. SDK legacy networking stays restricted. Public HTTP succeeded from the real guest. Rooted guest TCP/UDP to owned host listeners were refused, with specific destination counters (2 TCP packets,1 UDP packet); trusted namespace controls reached both listeners. Workstation-root raw-radio reach timed out. These checks do not establish two-live-guest or Windows/Linux acceptance.

The installer retains pinned archive URL, size, SHA1/SHA256 and licence identity across immutable-ROM eviction; image-specific userdata and keys are preserved. Stop invalidates an install generation so a late download cannot resurrect the VM. Source-level routing/protocol suites pass; actual app UI/image-switch acceptance is still in progress and tracked on B2106.

## D-2026-11-11-01 - the owner's rulings on the 2026-11-11 change analysis

The owner answered § 7 of the change analysis of 2026-11-11 on the same day.
Each ruling below is his, in his words where they are short.

1. **`B2097` Nobody mode.** *"Nobody mode is 'incognito' which should
   'discard' everything in that session."* Nothing a Nobody chat makes is
   kept: pictures are shown and not saved, every tool that writes what
   Pantheon keeps is withheld, and every way a chat ends deletes what it held.
   What stays open is the owner's next call: workspace and exec tools,
   `send_email`, admin tools and user-added MCP tools still run in Nobody.
2. **`B2098` skill publishing.** The floor for a learned skill to publish
   itself is at least 0.85. *"Any imported skill gets auto-published. Custom
   built skills and low-confidence system generated skills get dry-runs or
   corrective review before published (manually)."*
3. **`B2099`** fixed as filed.
4. **`B2100`** a built-in task runs on the model it picked, and *"user should
   be able to override"*: the Settings switch `task_model_over_task_choice`
   puts the Background Tasks model back over every pick. It is off.
5. **`B2101`** fixed as filed: a Forge launch renames only a row the Forge
   named, and Settings can rename an endpoint.
6. **`B2102`** fixed as filed: the mail Test does not reach the box itself,
   loopback, link-local or private addresses.
7. **The claimed port rows close on CI evidence.** A row whose `Verify:` names
   tests that pass in the suite on `dev` is done; a row whose test runs only in
   a browser CI does not install stays claimed and says so.
8. **CI on `dev`.** *"dev does get CI and it will merge to main before
   Windows/Linux worker acceptance."* Pull requests into `dev` always ran CI;
   pushes to `dev` did not until PR #61 (the owner, 2026-11-11: *"Add dev to
   CI"*).
9. **Code-scanning alerts** `#526`, `#528`, `#530`, `#531` and `#536` are false
   positives to dismiss. *"Dismiss false-positives."*

## D-2026-11-24-01 - wire what is unwired; remove only what is provably dead

The owner, 2026-11-24 18:33 UTC, verbatim: *"No dead code but we dont delete..
we wire it in where it's unwired and loop make the systems work. If its truly,
no shit dead code.. We can remove it."*

This supersedes `Law 1`'s *no deletion without a `DELETE` ruling* for the
wiring audit of 2026-11-24 (`B2150`–`B2163`), and for that audit only. What it
permits and what it cost:

1. **Wired** where the thing had a clear purpose and a live place to serve it:
   the document index records its retrieval hit rate (`B2152`), the Workbench
   asks the tile manager whether it is maximized (`B2158`), the Growth view
   asks only for the periods it offers (`B2159`), the capability reader
   registry is typed by the contract `base.py` declares (`B2160`).
2. **Removed** only where a search across `.py/.js/.html/.css/.md/.yml/.json/
   .sh`, tests and Dockerfiles included, plus `getattr`/`importlib`/route
   tables, was empty outside the definition, **or** the thing was superseded by
   a live replacement named on its row (`B2150`, `B2151`, `B2153`–`B2157`).
   Cost: two test files that pinned `RAGManager`, a wrapper the running product
   never built, went with it; an operator who ran `scripts/index_documents.py`
   by hand now re-indexes from Personal documents, which indexes under their
   own name instead of under nobody's.
3. **Left alone and listed** where the purpose is unclear, the surface is
   public, or the call is a product decision (`B2162`): the vector tool
   retrieval switch, `src/topic_analyzer.py`, `POST /api/auth/signup-toggle`,
   `mcp_servers/memory_server.py`, the test-only route shims, the
   maintainer scripts, `ge:inpaint-done`, and the test seams.
## D-2026-11-24-04 — every non-Python dependency to its newest release, Dependabot onto `dev`, branch protection on `main` only

The owner (Panick), 2026-11-24, verbatim: *"Branch protection. only on main.
No dead code but we dont delete.. we wire it in where it's unwired and loop
make the systems work. If its truly, no shit dead code.. We can remove it.
Delete duplicates but ensure anything that is deleted is \*truly\* unused. Need
all dependencies at the newest version and the platform made compatible with
current and future updates.. etc.. Re-audit as needed prior to performing
work.. There's been a lot of changes since then."*

This entry records what that ruling did to the non-Python dependencies
(`B2210`–`B2220`). Python dependencies, duplicates and dead code are recorded
by the other workers of the same day.

1. **Holds it overrides.** `D-2026-10-29-02` §4 (docx stays on 9.7.1) and §5
   (Mermaid stays on 11.x), and the holds filed under them — `B423`, `B424`'s
   `behind_ok`, `B1673` — and `B425`'s Pyodide `stable-0.27` line. Each was a
   "measure first" hold; each library was measured here before it moved, and
   the measurement is in its row: docx 9.16.0 (`B2219`), Mermaid 12.3.0 with
   `layout: 'dagre'` and `look: 'classic'` named so existing diagrams resolve
   as they did (`B2220`), Pyodide 314.0.8 with `enableRunUntilComplete` named
   (`B2215`). KaTeX 0.19.1 (`B2217`), Swagger UI 5.36.0 (`B2218`), DOMPurify
   3.5.0 and mammoth 1.13.0 (`B2216`) had no hold.
2. **Branch protection is `main` only** (`B2212`). `docs/security-ci.md` §1
   names twelve required checks, a pull request with no required approvals and
   no Code Owners review, admins not enforced, no force pushes or deletions,
   and no rule for `dev`. The settings themselves are the owner's to apply.
3. **Dependabot opens against `dev`** (`B2210`), and the weekly
   *Vendored freshness* job reads `dev` on its schedule.
4. **Held on purpose, each for a measured reason** (`B2214`): Rocky Linux stays
   on 9 (KasmVNC publishes no EL10 build, and Rocky 10 needs x86-64-v3); the
   SearXNG image stays where it is until it can be booted; scrcpy stays on
   3.3.4, because `control.py` speaks that release's wire protocol and the
   change needs a phone to check.
5. **Open for the owner.** elkjs, now inside `mermaid.min.js`, is offered as
   EPL-2.0 OR GPL-3.0-or-later; which offer Pantheon takes is not decided here
   (CREDITS *Licence scope*). SheetJS could not be re-checked from this
   environment (its CDN is unreachable); it is recorded at 0.20.3.
## D-2026-11-24-03 - every Python dependency at its newest, and the image on the newest Python that can carry it

The owner, 2026-11-24: *"Need all dependencies at the newest version and the
platform made compatible with current and future updates.. etc.. Re-audit as
needed prior to performing work.."*

1. **Every pin moves to the newest release on PyPI (`B2190`), majors
   included,** in `requirements*.txt`, `voice/chatterbox/requirements.txt` and
   the Android host's hash-checked lock. Where the newest cannot be installed,
   the pin is the newest that can, and the reason stands beside it:
   - `python-dateutil` 2.9.0.post0 (4.0.0 is out): `recurring-ical-events`
     3.8.2, the newest, which caldav reaches, declares `<3.0.0`. Dependabot's
     #93 was red for this one line.
   - `numpy` 2.5.5 needs Python 3.12; a 3.11 host keeps 2.4.6 under a marker.
     PyAV the same on the Android host (19.0.2 / 18.1.1).
   - `av` 18.1.1 in the speech sets: faster-whisper 1.2.1 cannot open a
     recording with 19 (`B1716`, unchanged).
   - `charset-normalizer` 3.5.1 (3.5.3 is out): from 3.5.2 it offers a
     Japanese codec for a GB line that quotes Japanese and `B1596`'s rule
     takes it, mojibake; the rule fix is `B2197`, filed open. *Closed
     2026-12-05:* the rule now asks the Japanese reading to read as Japanese,
     and the pin is 3.5.3.
   - `huggingface-hub` 1.33.0 (2.4.0 is out): fastembed, transformers and
     gradio all hold it below 2.0.
   - Chatterbox's `fastapi` 0.163.2: chatterbox-tts 0.1.7 pins gradio 6.8.0,
     which holds Starlette below 1.0, and FastAPI 0.164 needs 1.6.
2. **The image stays on `python:3.14.10-slim`, the newest 3.14, and does not
   take 3.15 (Dependabot's #92).** Measured with `uv pip compile` for CPython
   3.15.2: onnxruntime 1.32.0 (2026-11-13), the newest, publishes cp311-cp314
   wheels and no source, and fastembed (RAG, memory, tool selection),
   faster-whisper, Piper and markitdown's magika all need it;
   py-rust-stemmers 0.1.8 has no cp315 wheel either, and markitdown 0.1.8 on
   declares `<3.15`. #92's own build failed earlier, on
   youtube-transcript-api 1.2.4 (`<3.15`, fixed in 1.2.5, taken here).
   **What reopens this:** an onnxruntime release with cp315 wheels. The
   product's own code is checked on 3.15.2 meanwhile (the PR says which
   files), so the move is a pin change when it comes.
3. **CI runs the image's Python** (`B2192`): every `python-version` in
   `ci.yml` is 3.14, so `check-ci-contract.py` rule 10 excuses nothing. The
   supported floor for a host stays 3.11 (the launchers, `docs/setup.md`); it
   is held by ruff's `target-version = "py311"`, which refuses newer syntax,
   and by the markers in item 1, not by a second suite run.
4. **The test runner is not a runtime dependency** (`B2192`): pytest,
   pytest-asyncio and what only tests import live in `requirements-dev.txt`,
   which CI installs and the image does not. Packages the product imports
   directly and had only through another package are declared (`B2191`):
   starlette, anyio, jsonschema, defusedxml, huggingface-hub, and onnxruntime
   in the speech set.
## D-2026-11-24-02 - delete duplicates, but only what is truly unused

The owner, 2026-11-24, for the duplicated-code pass: *"Delete duplicates but
ensure anything that is deleted is *truly* unused."* With it, the same message:
*"No dead code but we dont delete.. we wire it in where it's unwired and loop
make the systems work. If its truly, no shit dead code.. We can remove it."*

This sits beside `Law 1` (add, never subtract) rather than against it: a
duplicate is a second definition of something that stays, so folding it
removes no behaviour. How it was applied on `claude/dup-1124`:

1. **One definition, the old names kept.** Where two modules defined the same
   thing, one keeps it and the other imports it under its old name, so every
   caller and every test seam (`monkeypatch` targets) keeps working. A name was
   removed only where a search of the tree (`.py`, `.js`, `.html`, `.md`,
   `.json`, `.yml`, `.sh`, Dockerfiles, tests, and dynamic lookups) found no
   reader.
2. **One trust store for pinned fetches** (`B2170`): certifi, or
   `SSL_CERT_FILE` when set, through `httpx.create_ssl_context()`, the owner's
   earlier pick. The pinned-IP defence in `FORBIDDEN.md` Part 2 is unchanged.
3. **Local host names** (`B2177`): a set that allows something may not widen
   and a set that refuses something may not narrow. Where two sites asked the
   same question with different members, the allowing set kept its members and
   the refusing sets took their union.
4. **Kept on purpose.** The two `pantheon_api.py` files (each agent bundle
   ships its own; a test holds them equal, `B2176`); the two "only a person
   answers" sentences, which the `B1870`/`B1926` merge kept apart (now under
   two names, `B2174`); and the pairs listed on `B2172`, which need a ruling or
   touch files open pull requests change.


---

## D-2026-12-19-01 — `orjson` 3.13.0 ships with four open advisories for thirty days

*Row `B2593`. The owner, 2026-12-19, asked to pin a fixed orjson; when told none exists, he chose:
"Record it for 30 days".*

**Decided:** Pantheon pins `orjson==3.13.0` in `requirements.txt` and records
PYSEC-2026-4403, PYSEC-2026-4404, PYSEC-2026-4405 and PYSEC-2026-4406 as accepted risks that expire
on **2027-01-19**. On that day `.pantheon/check-pins.py` fails until somebody checks PyPI again.

### What was measured

`pip-audit (blocking)` failed on every open pull request, all four findings against `orjson`
3.13.0, each with *"fixed in: none published"*. PyPI's own advisory data, read 2026-12-19, puts
PYSEC-2026-4403 and PYSEC-2026-4405 on every release back to 3.9, and GHSA-hx9q-6w63-j58v on the
older ones too, so no earlier pin is cleaner.

Pantheon never imports orjson. It comes with `chromadb-client` 1.5.9, which serializes every
request to the Chroma server with `orjson.dumps` and parses every response with `orjson.loads`.

### Why accept rather than wait

A blocking audit that is red on every pull request stops being read, and the next finding nobody
has reasoned about would sit unseen in it. The two `loads` bugs need a crafted response from the
operator's own Chroma server; `PYSEC-2026-4405` needs a released `memoryview`, which the client
never passes. The two `dumps` bugs are reachable in principle, because request bodies carry text
from documents, mail and web pages. That is why the window is thirty days, not the six months the
`basicsr` entry carries.

### What ends it

A fixed orjson release (pin it, delete the entries; the audit fails on a stale entry), losing
`chromadb-client`'s need for it, or the review date.


---

## D-2026-12-22-01 — Pillow 13.0.0 ships with one open advisory for thirty days

*Row `B2639`. The owner, 2026-12-22, told no fixed Pillow exists: "Record it for 30 days".*

**Decided:** Pantheon keeps `pillow==13.0.0` in `requirements.txt` and records CVE-2026-137940
(GHSA-rr9w-vmjp-9cg9) as an accepted risk that expires on **2027-01-21**. On that day
`.pantheon/check-pins.py` fails until somebody checks PyPI again.

### What was measured

`pip-audit (blocking)` failed on every branch from 2026-12-21 on one finding against Pillow
13.0.0, *"fixed in: none published"*. PyPI's advisory data, read 2026-12-22, puts it on 12.3.0 and
12.2.0 as well, beside the fifty-seven advisories 13.0.0 cleared (`B1743`).

The bug is in `PIL.ImageMath`'s integer divide and modulo. Pantheon's own code never names
`ImageMath`, and no installed package but Pillow calls it.

### Why accept rather than wait

A blocking audit that is red on every pull request stops being read. Nothing in Pantheon reaches
the code, but a dependency could start to, so the window is thirty days, as `orjson`'s is.

### What ends it

A fixed Pillow release (pin it, delete the entry; the audit fails on a stale entry), any caller of
`ImageMath` with a divide or modulo, or the review date.

---

## D-2026-12-22-02 — SSH reaches a host by a five-minute certificate, which amends `D-2026-09-11-01`

*Rows `B2663`–`B2665`, phase H2 of the host-access plan. The owner, 2026-12-19, on the plan's three
ways in: "Why not options for all 3?"; 2026-12-22: "Knock them out, and you have my yes on SSH
certificates - imports." And 2026-12-20: "All encryption should incorporate post-quantum".*

**Decided:** Pantheon may reach a host over SSH, but only with a certificate it signs for one call.
`D-2026-09-11-01` refused *host SSH credentials in the container* because such a credential
*survives the container and works from anywhere*. A certificate made this way is neither, so the
refusal stands for stored keys and does not cover this:

- **It does not survive.** A new key pair is made for each call, signed for five minutes (one minute
  back for clock skew) and deleted with the call's folder. What Pantheon keeps is the CA's private
  key, sealed with the install key like every other secret, never shown again, and never on a host.
- **It does not work from anywhere.** The principal is the host (`pantheon-diag-<id>`), so a
  certificate for one host opens no other; it carries `force-command` of the diagnose table, so it
  runs nothing else; it carries no PTY or forwarding; and an admin can pin `source-address`.
- **A host decides what it trusts**, on its side of the boundary: its setup script, which its owner
  reads and runs as root, trusts the CA for one account through `AuthorizedPrincipalsFile` and reads
  a revocation list that a timer fetches every five minutes. Removing a host revokes its key id; a
  replaced or rolled-over CA key is revoked by key.
- **Post-quantum or nothing.** A call offers only hybrid key exchange (`mlkem768x25519-sha256`,
  `sntrup761x25519-sha512`), and a host that agrees to none is refused, not reached classically. An
  admin can require ML-KEM alone. OpenSSH has no released post-quantum signature, so the CA and
  certificates are Ed25519 (or the owner's imported key); what a recording could later break is the
  session key, and that is the half protected now.
- **Imports.** An admin may import the owner's own CA (Ed25519, ECDSA, or RSA of 3072 bits or more,
  passphrase taken once and stripped), so hosts already trusting it need no new key.

**What it costs:** a host keeps a trust line and a timer it did not have, and a stolen CA key signs
for every host until it is rolled over — the same blast radius as the install key that seals it.
**What would reopen it:** a released OpenSSH post-quantum signature (move the CA to it), or a need
for any tier but diagnose (H5 adds a change tier through its own principal and its own approval).

---

## D-2026-12-22-03 — the outbound runner requires ML-KEM through a TLS process of its own

*Rows `B2666`–`B2668`, phase H3 of the host-access plan. The owner, 2026-12-22: "Knock them out";
2026-12-20: "All encryption should incorporate post-quantum".*

**Decided:** a host that dials Pantheon does so over mutual TLS 1.3 with ML-DSA-65 certificates from
a runner CA Pantheon keeps sealed, and the key exchange must be X25519MLKEM768: a runner or a
listener that cannot agree to it fails the handshake. Both ends therefore need OpenSSL 3.5; a host
without it is reached by SSH (`D-2026-12-22-02`), which needs only OpenSSH 9.0 for sntrup761.

**Why a process of its own.** Python 3.14's `ssl` cannot set key-exchange groups
(`SSLContext.set_groups` is 3.15) and OpenSSL 3.5 still accepts X25519 when asked. The only way to
require the hybrid group today is OpenSSL's configuration (`Groups = X25519MLKEM768`), which is
process-wide; Pantheon's own process makes TLS connections that must not be narrowed (a model
server, a mail server, Postgres). So the listener is `src/host_runner_tls.py`, a stdlib process
started with that configuration, holding only its certificate, and relaying each connection to
Pantheon on loopback with the peer's name and serial and a per-start secret. The runner does the
same on the host by starting itself again. When the image moves to Python 3.15, `set_groups` is used
in both places as well; the process stays, because it costs little and keeps the listener's key out
of Pantheon's memory.

**What it costs:** a port to publish, a second process, and OpenSSL 3.5 on every runner host.
**What would reopen it:** Python 3.15 in the image and on hosts (fold the listener back in if
wanted), or a reason to accept a runner without ML-KEM — which the owner's standing ask rules out.

---

## D-2026-12-22-04 — a host fix asks every time, and is approved once, as a whole

*Rows `B2672`–`B2674`, phase H5 of the host-access plan. The owner, 2026-12-19: "Apollo, post card
creation, can also alert the user "error detected" and can resolve any/all issues as need be";
2026-12-22: "Knock them out".*

**Decided:** a change to a host is the `host` tool's `fix` action: the finding, the exact commands
and the check. It waits for its own card on every rung, tainted or not, and no standing yes covers
it: not a task's or chat's earlier yes, Auto, Computer Use, a hire's table, a person's allow rule or
Apollo's earned trust (`tool_capabilities.asks_every_time`). The card offers `approve_once`, which
runs exactly the sealed commands and lifts the gate for nothing after them, and Dismiss; Edit is a
dismissal plus the corrected steps sent back, which return as a new card because the seal binds the
commands. On the host the change runs through `netagent/change.py`: the hold file, the compiled
guard, then the command as the change account, root only through its sudoers list.

**Why every time.** What a fix runs was written by a model that read the alert text and the host's
own logs, both outside content. Autopilot (phase H8) is the one way past, and only through
playbooks.

**What it costs:** a card per fix, also for someone who would trust Apollo with more. **What would
reopen it:** Autopilot, which is its own decision.

## D-2026-12-22-05 — a group's fix card is answered by anyone the group lets fix the host

*Rows `B2675`–`B2677`, phase H6 of the host-access plan, as approved on 2026-12-22 ("Knock them
out"): "A group-owned host's card goes to its members with change rights, and the first to answer
wins."*

**Decided:** on a group's host, the group's owners and managers may approve fixes and its members
may diagnose; the group's owner (or an admin) changes that per person and per host, and *Fix hosts*
(`can_change_hosts`) is still required. An alert on a group's host opens the goal of the first of
them (owners first, by when they joined). `POST /api/tasks/{id}/runs/{run_id}/answer`, until now
the task owner's alone, also takes an answer from someone else, for one kind of card only: a
`host` fix, on a group's host, that this person may fix as the run's owner would resolve it
(`hosts.may_answer_fix`). The approval stays sealed to the owner, single use and bound to the exact
commands, so the first answer wins and every later one is a 409. A member's answer is an
access-audit row naming who answered whose run. Nothing else about another person's run is
readable or answerable.

**Why not the goal owner alone:** a group runs a host together, and a fix that waits on one person
who is away is the outage the group exists to avoid.

**What it costs:** whoever answers acts in the goal owner's run, under the goal owner's reach to the
host; the audit names them. **What would reopen it:** a fix card that should go to the group as a
whole rather than through one member's goal, which would need group-owned goals.

## D-2026-12-22-06 — a playbook's commands are known before it is proposed

*Rows `B2678`–`B2680`, phase H7 of the host-access plan, as approved on 2026-12-22 ("Knock them
out"): "Each host has named actions with fixed command templates, parameters from a fixed set, and
a verify check … Under Autopilot, Apollo can only pick a playbook and fill its parameters."*

**Decided:** a playbook's parameters are choices from a list, never free text: the playbook's own
(the journal's 1, 3, 7, 14 or 30 days) or one its host's owner keeps (services, containers, VM and
container ids). So every command line a host's playbooks can produce is enumerable, and the ones
run as root are written into the host's sudoers drop-in one by one, with no wildcard, beside the
owner's own list (at most 200). A starter playbook's template is code; a host's own playbook is
named by an id carrying a digest of its definition, so a card proposed before an edit is refused
after it rather than running the new commands. A play is a fix: it asks every time, as
`D-2026-12-22-04` decided; Autopilot (phase H8) is where a play may run without a card.

**What it costs:** a host's owner lists its services and containers, and re-runs its setup script
after changing them. **What would reopen it:** a parameter that has to be free text, such as a
path; that would need its own escaping and its own sudoers rule, and is not offered.

## D-2026-12-22-07 — Autopilot: a host's playbooks run without a card inside a window

*Rows `B2681`–`B2684`, phase H8 of the host-access plan. The owner, 2026-12-19: "and can even be
selected into an "Autopilot mode" where it automatically acts because the user is, say, on
vacation"; 2026-12-22: "Knock them out", on the plan's defaults (decisions 2 to 5 and 9).*

**Decided:** a person opens a window over named hosts, for at most 14 days. Inside it, a `host`
`play` of one of those hosts' playbooks that removes nothing runs without a card, for the run of
anyone who may fix that host. A `fix` of commands a model wrote, and a playbook that removes things,
keep their card. One change in flight per host, at most 3 an hour per host, one host per run; past
a limit the play is asked as a card. A failed step, a failed check or a refusing host stops
Autopilot on that host until someone turns it back on, and two failed fixes do too; the person and
their backup are paged. Turned on only by a person holding `can_auto_approve` and
`can_autopilot_hosts`, for hosts they may fix (a group's host: its owner), on their acceptance of
its warning (`AutoApproveAcceptance.subject = "autopilot"`), re-checked at every call; never by a
token. Off never asks: Apollo's pane, every notice, Settings, the admin's switch for every window,
and the host's hold file. Only the copy holding the `duties` lease acts. It is the fifth amendment
to FORBIDDEN Part 2's post-external gate.

**The adversary:** whoever wrote the alert or a log line the lead reads can choose which of a
host's non-removing playbooks runs, with which listed value. `D-2026-12-22-06` bounds that to
commands known in advance.

**What it costs:** an outage can be met by the wrong playbook, at most three times an hour per host
before a person is asked. **What would reopen it:** a destructive playbook under Autopilot (decision
3 says never), or a free-form fix under it (decision 2 says never).

---

## D-2026-12-24-02 — What an agent may write on a person's infrastructure map

*Rows `B2720`–`B2723`. The owner, 2026-12-24: "As Apollo talks to the user, it can also add endpoints
like this based on conversation (like memory)".*

**Decided:** Apollo writes an entry on its own only when its name and its address are both in the
person's own messages in that chat, near each other. Everything else a model asks to write is a
suggestion the person adds or dismisses. No tool can link a login.

### Why hold it to their words

An agent reads pages, files, mail and what services answer. A false entry is a name that points
somewhere else, and the next "check it" or sign-in would go there. The server already seals each
message a person sends (`tool_approval_scopes.seal_person_message`), so what they typed can be told
from what only stands in the transcript. An attached file's text is cut off, and a guest's words in
someone's chat are not its owner's.

### What was weighed

- **Ask before every write.** Safe, and a card for each machine in a sentence that names five. The
  change can be undone from the card, and it opens no door, so the card would buy little.
- **Trust the model and scan for injection.** A model that was fooled is the one that would be asked.
- **A drawing library.** The Workbench's canvas joins an outgoing port to an incoming one and has no box
  in a box, and a new library would be weight for a layout of two hundred lines. The map draws its own
  SVG and shares the Workbench's zoom and fit.

### What an entry never does

It grants no reach. An untrusted network is still never connected to, a run's scope and the LAN switch
still hold, a host is still reached by whoever Host access says, and a login still asks the way its
owner set it.

---

## D-2026-12-25-01 — A backup is sealed or it is not made

*Rows `B2451`, `B2452`.*

**Decided:** `pantheon-backup snapshot` seals by default and refuses to run without a passphrase;
`--plain` is the only way to an unsealed one. The key is derived from the passphrase and used with
AES-256-GCM, so there is no public key in it for a quantum computer to break. The move of the
account files (`B2452`) keeps no retired copy, unlike `B2453`, because that copy would be the plain
secrets.

**What it costs:** a scheduled backup from before this stops, with an error that says why, until it is
given a passphrase, and a lost passphrase loses the backup. Going back past the account move means
restoring the backup taken before it. **What would reopen it:** a way to hold a recovery key off the
machine that needs no passphrase on it.

---

## D-2026-12-25-02 — A day untouched ends a session, ninety days ends a token

*Rows `B2740`, `B2741`.*

**Decided:** both limits ship on, at values that interrupt little, and an admin sets either. Only a
person's own input keeps a session alive; a page that polls does not. An upgrade starts every
session's clock and gives no existing token an end date.

**What it costs:** someone who comes back after a day away signs in again, and a script on a new token
stops after ninety days unless it was given longer. The self check says so two weeks ahead.
**What would reopen it:** a framework an operator must meet that names its own number.

---

## D-2026-12-25-03 — Admin changes are recorded at the gate, and four trails share one writer

*Rows `B2745`, `B2746`.*

**Decided:** the admin gates mark the request and one place writes the row, so a new admin route is
covered without anyone remembering to add it. Never a request body; a settings value only when it is a
switch, a number or a listed short choice. An erased person's sign-in rows are blanked with their
hashes kept, and a later chained row names each one; a blank row that nothing names is a break. Rows
from before the upgrade are counted as unchecked and never given a hash afterwards.

**What it costs:** one row per admin change for six years, and a sign-in row now holds the client's
address. **What would reopen it:** auditing reads of unlabeled data, which is far more rows and needs a
retention of its own.

---

## D-2026-12-25-04 — The copy outside is what proves the chain, and only a signed-in admin says where it goes

*Row `B2747`.*

**Decided:** someone who can write the whole database can remake a chain, so rows leave with their
hashes for a system the admin chooses. Delivery is at least once and in order, and retention waits for
it. No address is filled in. The assistant and API tokens cannot add, change or remove a destination,
and a stored credential is not sent to a changed address. No switch turns certificate checks off; a
private authority is added instead. Plain TCP, UDP and `http://` stay possible because Wazuh's own
listener takes no TLS, and the form says what each gives up.

**What it costs:** a destination that is down for long holds old rows in the database, and a row can
arrive twice; `row_hash` identifies the repeat. **What would reopen it:** a log server that requires
client certificates.

---

## D-2026-12-25-05 — `up` never replaces an image that is already there

*Rows `B2750`, `B2361`.*

**Decided:** no `pull_policy` in the compose files. `up` downloads the published image when there is
none, builds when nothing is published, and leaves an existing one alone; `docker compose pull` is how a
published image replaces a local one. Measured on four Compose versions. The version moves ahead as
soon as a release is out.

**What it costs:** someone who built 0.3.0 before its release must run `pull` once. **What would reopen
it:** a Compose change to the unset default.

---

## D-2026-12-25-06 — Images are signed keyless, and CI starts what ships

*Rows `B2751`–`B2754`.*

**Decided:** Sigstore keyless signing tied to `docker-publish.yml`, with no key to hold; an image
without an SBOM and full provenance gets no name; pull requests sign with a throwaway key and write to
no public log. CI starts Compose, the chart and the host-access tests from one set of images.

**What it costs:** each publish is entered in Sigstore's public log, and the signatures are ECDSA, not
post-quantum, because no registry standard has one; that matters for forging a signature on the day,
not for anything recorded now. VM and phone guests, GPUs, arm64, Swarm and the operator's own proxy stay
unproven by CI. **What would reopen it:** a registry signing standard with ML-DSA.

---

## D-2026-12-25-10 — "Use the VM" means its screen, and its power switch needs no card

*Rows `B2760`–`B2763`. The owner, 2026-12-25: "if the user requests the Agent to use the VM instead of any
CLI... the LLM should do so. Thats one of the reasons we put it in. The user can watch the job get done", and
"It should be able to power cycle the VM as well... It should notify the User, but ultimately it should be able
to power on/off and reboot the VM as it needs to."*

**Decided:** a person's plain ask for the VM is read from their own words by the server and held for that job: the
tools that would do the work unseen are off, and `computer` is on. The VM's own power switch files a notice and raises
no card.

### Why the server holds it, and not a sentence in the prompt

The prompt already said to use the desktop when the person asks to watch, two lines above a stronger rule to prefer the
shell, and models followed the stronger one. A tool that is off can't be preferred. The refusal says why and what to do,
so a model of any size gets there. Only the person's messages are read; a page that says "use the VM" moves nothing.

### What was weighed

- **Every mention of the VM is an ask.** "Install it on the VM" may be a target. Such a message is told to the model,
  which judges, and nothing is withheld.
- **Leave the ask to the composer's switches.** Chat mode sends Shell as off without showing it, and Shell governs the
  desktop, so the plainest ask was refused with "turn Shell on". Words for this job beat a switch for every job, for the
  screen alone: no shell comes back.
- **A card for the power switch.** He asked for none. What a card would have caught is a restart under someone's work,
  so that is what is checked instead: who holds the screen, what is running, what else of theirs is in there, what is open.
- **Give the switch the feature's own on and off.** An admin's *off* is a decision about who may use a workstation, and
  no agent reverses it.

### What a restart does to the job that asked for it

The step answers when the VM is back, with its screen, so the job goes on from the next round and nothing has to be
resumed. A reboot typed inside the VM ends the machine and the host starts it again with its settings; the step in
flight says so, and a click aimed at the screen that went away is not sent.

**What would reopen it:** a person losing work to an agent's restart that the checks let through, or a hypervisor
that can restart one person's part of a shared machine.

---

## D-2026-12-25-07 — One plan, one yes, and what may put a network back

*Rows `B2727`, `B2728`. The owner, 2026-12-25: "then apollo can access everything it needs ... and the
vault is where the credentials get injected in for Apollo to fully (and I mean fully) automate NetOps."*

**Decided:** a change to a person's infrastructure is one plan on one card. It names things on the map,
in order, with the way back and the proof. It asks every time, in every mode. A step is a command through
the host's own gate or a web request to the thing's own address, signed in with the login linked to it.
None of the rules a step meets is widened.

### Why one card and not one a step

Setting a service up and opening a port to it crosses three machines. A card a step would ask about the
second before the person can see what the first is for, and a no in the middle leaves the first standing.
The whole plan can be judged, and undone, as one thing.

### Why it asks even in Auto

The map says what is where, and an agent reads pages and answers from those same machines. `B2672` already
holds a host fix to its own card for that reason. A plan reaches further than a fix, so it is held the same.
Autopilot stays what it was: playbooks a person listed, on hosts they named.

### Why the timer is on the host

A rule that cuts Pantheon off also cuts off the undo. So the host is given the undo before the change is
made, and keeps a clock Pantheon has to stop by signing in again. It survives a restart. A web API has
nothing to keep a clock in, and the card says that rather than leave it to be found out.

### What was weighed

- **A module per product.** Each firewall and hypervisor has one somewhere. The owner's names are examples,
  and a list of products is out of date the day it is written. The model knows the APIs; Pantheon gives it
  an address, a sealed login and a card.
- **Any command as root on a host.** It would let a plan do everything, and make the card the only thing
  between a poisoned page and root. The lines listed on the host stay the limit. Moving it is the owner's
  choice to make: he made it later the same day, for hosts a person picks (`D-2026-12-25-09`).
- **Undoing the step that failed too.** Its undo may remove what stood there before it. The outcome names it
  instead.

---

## D-2026-12-25-09 — Any command as root, for approved plans, on hosts a person picks

*Row `B2731`. The owner, 2026-12-25, asked whether a plan keeps to each host's list or may run anything as
root on hosts he picks, with his look at the plan as the only safeguard: "Any root command".*

**Decided:** a switch on each host, off by default. On a host with it on, a step of a plan a person approved
may run any command as root. Every other host keeps its list, and so does everything that is not such a plan.

### Why an account of its own

Giving the change account all of `sudo` would have been one line. A fix, a playbook and Autopilot use that
account too, and nobody was asked about those. With a third account the host tells them apart: only a
certificate made for a plan's step opens it, and taking the switch back closes it at once, whether or not
the machine was set up again. Over Tailscale SSH there is no certificate; the tailnet policy has to let that
account in, and `docs/setup.md` says what that means.

### Why the word has to be on the card

The person's look is the safeguard, so what is root has to be where they look. A step runs from that account
only if `sudo` stands in the text they were shown, and the card marks it. A command that builds the word as it
runs gets the ordinary account and fails.

### What stays

The guard compiled into the host's gate still refuses what it refuses for everyone (formatting a disk, a
restart, a new user account), and the hold file still stops everything. The first is
now said before the card, not halfway through the plan. Neither is a wall against a plan that is root, which could
remove them: `THREAT_MODEL.md` says so.

---

## D-2026-12-25-08 — The map is one drawing, let in with one press, and told in sentences

*Rows `B2724`–`B2726`, `B2729`, `B2730`. The owner, 2026-12-25: "Drag-And-Drop then Label. Then, I'd like
them to "link" vault credentials, not the actual credentials"; "store its state in a way an LLM would find
most useful".*

**Decided:** Network and Settings → My infrastructure are two seats at one map: the same rows, the same
drawing code, the same undo. A machine lets Apollo in through a login used once, by the person, after they
said yes to its key. What a model reads of the map is sentences with the facts already worked out.

### Why sentences

Measured, not judged by eye: `scripts/network_map_suite.py` asks questions with one right answer over the
same map written five ways, and has a model draft real plans that the real parser and the real map accept or
refuse.

| Model (4-bit, on a CPU runner) | What a turn is told now | All of it, in sentences | A line each | A tree | JSON | Calls it would carry out |
|---|---|---|---|---|---|---|
| Qwen2.5 1.5B | 18 | 13 | 8 | 8 | 8 | 8 of 8 |
| Qwen2.5 3B | 19 | 14 | 6 | 10 | 11 | 5 of 8 |
| Llama 3.2 3B | 16 | 10 | 9 | 9 | 12 | 8 of 8 |
| Qwen3 4B | 15 | 13 | 10 | 7 | 10 | 8 of 8 |
| Qwen3 8B | 22 | 15 | 9 | 8 | 14 | 6 of 8 |

*Right of 22 questions, over two maps of about twenty things; a call counts when it is the right one and Pantheon would carry it out.*

Small models lost the thread in a tree and in JSON: what is inside what, and which address a service without
one answers at, had to be worked out on the way. So the text says it: "runs in", "answers at", "how to change
it". Only what a turn names is told in full, and past 40 things the list is one short line each.

### What was weighed

- **A separate network document.** Two copies of one network disagree by the second week.
- **The Workbench's canvas.** It joins an outgoing port to an incoming one and has no box in a box.
- **Saving the first login for Apollo to sign in with.** It would work, and it would be root's password in use
  every day. The accounts the setup script makes have a list of what they may do.

---

## D-2026-12-25-20 — The out-of-band network is closed to everything but its consoles

*Rows `B2790`–`B2795`. The owner, 2026-12-25: "inform Apollo that this network is one of the highest
privilege networks... and MUST be safeguarded and protected"; "Plan for being platform agnostic tbh....
so let's include as much as we can".*

**Decided:** an out-of-band network is a mark an admin puts on a network. From then on nothing of the agent's
goes there except through a console a person set up, and the kernel holds that where Pantheon runs the
machine the command runs on. Consoles are off until they are turned on.

### Why closed first and opened by one door

A console is the way in to everything and has nothing of its own to protect it: no command has an exit code,
whoever is signed in stays signed in, and a break at the wrong moment is a boot loader. A list of things Apollo
must not do there would always miss one. So the network is closed to every tool, one added tomorrow
included, and the one door knows what a console is.

### What the door asks

- A person at a screen sets a console up and says yes to its key. No tool, token or schedule can.
- Lines that look are an allow-list, by the family of the command line and never by a brand.
- What can't be taken back is never typed by Apollo at all, rehearsed or not.
- Pantheon does not type into a session that is someone else's, a question, or a boot loader.

### Old gear

Post-quantum key exchange is asked for as everywhere. Much management gear can't. Refusing it all would leave a
person with the vendor's own client and none of this; quietly allowing it would break the rule this
product makes. So it is a choice, off as shipped: an admin sets how far (`consoles_old_gear`), then a person
says so for each thing. An older SSH key exchange exposes a session someone records now to a computer that may
exist later. Telnet exposes the login and the session today to anyone on that network, who can also type
along, so Apollo changes nothing over it. SSH that only SHA-1 opens is refused either way.

### What was weighed

- **A serial break.** Not offered: on most gear it is the door to password recovery.
- **IPMI.** Not offered: its login can be taken from it by anyone who can reach it.
- **A list of products.** What a product is called says little about what its firmware does.

---

## D-2026-12-25-21 — A change on a console is rehearsed on a spare, or a person types it

*Row `B2796`. The owner, 2026-12-25: "zero destructive commands unless backed up by tested blast radius, and
other failsafes".*

**Decided:** *tested* means Pantheon saw it happen on a device of the same model and version that a person
marked as a spare. The evidence is tied to the exact lines, undo and checks, the device's serial number, model and
version, and what the map says depends on it, and lapses after seven days. Without it nothing is typed.

### What it does not show

A spare is not the real one: what is plugged in, and configuration the two don't share, is not tested. The card says
how many lines differ. A device with no spare, one the map shows nothing hanging on, and one the way back runs through
are a person's to change; Apollo writes the lines out.

### Why nothing is saved

After a change the running configuration is new and the saved one is not. A restart brings the old one
back, which is the last way out when everything else failed. Saving it is the person's.

---

## D-2026-12-25-22 — A drawn zone is what is wanted, and its edge moves only on a person's Go

*Rows `B2797`–`B2799`, `B2786`–`B2789`. The owner, 2026-12-25: "The moment that gets drawn, Apollo should verify the change, and
then make the change where applicable"; asked whether it waits or runs by itself, "Wait for my Go"; "these
are protected and rule based boundaries. They shouldnt be auto-piloted."*

**Decided:** drawing a zone, a line or a thing in a zone says what the network should be. Apollo looks at what is
there, prepares one plan and waits. That plan is the only way an edge changes: not a fix, a playbook, a schedule,
Autopilot, another agent, Auto mode, or a host where any command may run as root.

### Why the plan is prepared without being asked for

Finding out what is there and what would have to change costs nothing and changes nothing. The drawing has to rest for twenty
seconds first, so a slip of the hand starts nothing.

### What is said, and never more

- A zone reads *not in place yet* until a plan ran or the person says it is so, and *holds* only when each try was held.
- A card says *closes* only of a rule that can do nothing else. What can't be read says so.
- An edge is on the person's firewall, router and switches. Pantheon holds Apollo to it and tries it; it is not the wall.

### What reading a command can't hold

A program beside Pantheon with its own way into the firewall (an MCP server somebody added), a script whose text
doesn't show what it does, a name that only DNS turns into the firewall's address, and, in an approved plan, a shell
that hides its command on a host with any command as root. `THREAT_MODEL.md` lists them.

---

## D-2026-12-26-01 — A question may be read as root, where a person ticks it, and by nothing else

*Row `B2902`. The owner, 2026-12-25: "Give Apollo ALL of the tools and skills necessary for full DcOps/NetOps".*

**Decided:** a host answers a fixed table of questions, and those marked in that table for it may run as root on
a host whose person ticked *Questions may read what only root can*. The box is offered ticked when Apollo is let
into a new machine, in sight, above the button that does it. On every host there already is, it is off.

### Why

Firewall rules, disk health, memory slots and backup logs answer only root, and they are most of what an operator
looks at first. Without this, "is the disk failing?" came back as "permission denied", and the ways round it were
worse: running the agent as root, or a card for a command that only looks.

### What holds it

The sudoers file names one program with one word and no wildcard. The program belongs to root, starts isolated from
the folder and the environment it is called in, reads the question the way it always did, and answers only a marked
one; there is no command in it to send and no path. The mark that lets it ask at all is a file the setup script makes
and takes away with the box.

### What was weighed

- **Listing the commands in sudoers.** `smartctl *` as root writes to a disk; every program would need its own safe
  form, kept in two places.
- **Reading as root everywhere.** It grants something on machines whose people were asked about something else.
- **The account a plan runs as root from.** It is for changes, behind a card. A look has no card, so it gets no door
  a change could use.

---

## D-2026-12-26-02 — What a maker's gear takes, and what only looks there, is held in code, not told to a model

*Row `B2904`. The owner, 2026-12-25: "include as much as we can"; 2026-12-24: "Dont use my examples as absolutes".*

**Decided:** a sheet says how to work one maker's gear, and is text a model reads. How a login is used there and
which requests only look are `src/infra_gear.py`, by the sheet's name, from the maker's own documents. What is not
in it is signed in to as before, and looked at by a GET that holds no word that does something. The gate reads the
sheets that ship and never one a person or a model wrote.

### Why

`read` runs without a card because it can't change anything, and that was not so: on a Palo Alto a GET commits, on a
Synology it restarts the box, on Junos and Technitium it deletes. The other way round, an Arista, a Nexus, a Kea and a
Zabbix answer no question without a POST, so a model that did as told got nowhere. Neither can be left to a sentence
in a prompt. A session's token is made, carried and ended here for the same reason: a model that signs in itself sees
what it signs in with.

### What was weighed

- **A plugin or a vendor's SDK for each.** Forty dependencies and their updates, some of them not free, to send
  requests this product can already send.
- **Sheets in every prompt.** 41 of them are 110,000 characters. Each comes with the thing it fits, when it is named:
  two at most, under 3,000 characters each.
- **Refusing every POST in `read`.** Safe, and it leaves the most common switches in data centers unreadable.

### What stays

The sheets were read in the documents and tried against stand-ins that answer as those say. A real box can differ by
version. A sheet names the version it was read in so that a wrong answer can be traced.

---

## D-2026-12-26-03 — A switch's command line is worked by Pantheon, and the model writes only the lines

*Rows `B2910`, `B2911`, `B2916`. The owner, 2026-12-25: "Give Apollo ALL of the tools and skills necessary for full DcOps/NetOps etc..."; on boundaries: "They shouldnt be auto-piloted."*

**Decided:** a plan names the lines to type and the lines that undo them. Signing in, entering configuration, the device's own put-back timer, proving the way in still works, keeping the change and saving it are `src/command_lines.py`, one dialect each in `src/cli_dialects.py`. Erasing, restarting, firmware, accounts, keys, and the way Pantheon signs in are refused whatever the plan says. A thing in an out-of-band network is not reached this way at all.

### Why

The lines that cut a person off from a switch are ordinary ones, and the order of the lines around them (timer first, save last) is what makes them survivable. A small model gets that order wrong some of the time, and once is enough. The makers' timers put a change back even when Pantheon is the thing that was cut off.

### What was weighed

- **A library that speaks to every maker.** It carries its own sign-in and its own idea of what is safe, and the guards on consoles would have to be written a second time around it.
- **Letting the model type, as on a console.** Every line would need its own yes, and a change half typed is the worst state a switch can be in.
- **Allowing old key exchanges because many switches have no other.** The owner asked for post-quantum or hybrid. It stays refused until he says otherwise twice: *Old gear*, and a tick on that one device.

### What stays

NX-OS and anything that only talks like a Cisco have no timer. The card says so, and the change is typed back if a check fails. None of it has met a real switch.

**Changed the same day (`B2923`):** the change was kept as soon as Pantheon could sign in again, before the plan's checks, so one that let it in and broke what it was for stayed if Pantheon then stopped. The timer now runs five minutes instead of three and is ended last, once every check has passed. That holds for a plan's last steps, on three devices at most: a device has one timer, and what other kinds of step take can't be told.

---

## D-2026-12-26-08 — What deletes or overwrites asks, whatever the chat has read

*Rows `B2950` to `B2955`. The owner, 2026-12-26: "What this list ultimately gives up front is refinement."*

**Decided:**

1. `StopCondition.BEFORE_DELETING` is in the floor of every rung. The sentence beside the mode switch, *"a step that deletes or overwrites something still asks"*, is true of a chat that has read nothing from outside. Only what is known to delete is asked about: a command that can't be read asks for the reasons it did before.
2. A card says "reversible" only of a command known to look or to have a plain opposite, or of a known program with its way back in the plan. Everything else is destructive.
3. An edit to a synced event is made in the server's copy of it, and one the server's copy can't take is refused and tried again, never written over.
4. An airgapped space's edge is asked for outside Apollo as well. A read that fails is answered "inside", which only withholds.
5. A chat's copy of its provider key is sealed as every other secret is, by the post-quantum-safe AES-256-GCM of `src/secret_storage.py`.

### What was weighed

- **Asking only in Manual.** Auto's own warning says a deletion still asks, and it is the mode where nobody is looking.
- **Letting a scheduled prompt delete as it did.** A model writes a schedule as easily as a person, so it would have been the way around the question. A workflow step and a hire allowed to delete are the two answers a person gives ahead of time.
- **Asking again after *Allow for this chat*.** The person has answered for that chat. It would be a second question about the same thing.
- **Dropping the chat's copy of the key and reading the endpoint's each time.** Smaller, but a chat can hold headers no endpoint has, and those would be lost.
- **Keeping the notes, events and documents made from an airgapped chat inside the space.** A person who asks for a note is told where it goes. It is theirs to put there, and spaces have no files of their own yet.

### What stays

Clearing scratch files asks in Manual too, unless the chat is told to allow it. A backup made before `B2955` holds the chats' rows as they were then. A package upgrade and a disk that grows are not called destructive, as `B2924` has it: they remove nothing, though neither has an opposite.

---

## D-2026-12-27-01 — A command a person approved belongs to its machine, whatever it is and however long it takes

*Rows `B3060`–`B3066`. The owner, 2026-12-26, asked whether long jobs should run to the end, with live progress: "Yes, fix the cut-off".*

**Decided:** the change gate starts every approved command as a process of its own (`netagent/change.py`, `@long`) and Pantheon asks how it stands (`src/host_jobs.py`). There is no time limit on the job and no list of commands that take long. A connection, a chat and a Pantheon can all end without ending it. Its end is what the machine says it is; where the machine can't know, that is what is said. A plan cut off by a restart goes on by itself, from the end of the step it was on (`src/infra_resume.py`).

### Why

A command was ended after five minutes on the machine and half a minute later here. An upgrade cut off there leaves packages unpacked and not configured, and the plan called that a failure and began to undo it. `B2920` let jobs with a known name go on for two hours. Anything else, a backup script or an image pulled by another tool, was still cut off, and after a restart nobody read how it had ended.

### What was weighed

- **A longer limit.** Any number is too short for some disk and too long for a command that hangs.
- **`systemd-run`, `tmux` or `at`.** Not on every machine, and each needs a right of its own. The gate is there already, and needs only what it had.
- **Only for commands known to take long.** The list was wrong the first time somebody wrapped one in a script.
- **Leaving the rest of the plan to the person after every restart.** Then an update of Pantheon at night leaves work half done that a person had said yes to. After more than an hour away it is left to them, since a yes is for now.
- **Answering a question it stands at.** What answers is a guess with root's rights. It is named, and the person decides.

### What stays

A machine set up earlier has the old gate until its setup script is run again, and is told apart by what it answers. A job whose watching process was killed on the machine is followed to its end, but how it ended is not known. On Windows a stop ends the job at once, without the half minute.

---

## D-2026-12-27-10 — Access a person can give is asked for on the card of the thing it is for

*Rows `B3040`–`B3046`. The owner, 2026-12-26: "When Apollo needs elevated permissions or privilege.. It should ask for it. Not be outright denied."; 2026-12-25, on zones and out-of-band: "these are protected and rule based boundaries. They shouldnt be auto-piloted."*

**Decided:** where the person in front of Apollo could lift what stops it, it asks there and then, once, on the card that also holds the plan. Pantheon words the ask from the sealed call. A yes covers that plan and ends with it; *from now on* is a box of its own, off. Someone who can't lift it is told who can, by Pantheon and not by the model. What protects other people, or a boundary somebody drew, stays a refusal and never becomes a button.

### Why

The plan was approved first and refused afterwards, and a model then described the way out in words of its own, two steps of six wrong. A right is best judged beside the exact thing it is for: a settings page asks for all of root to run two commands.

### What was weighed

- **A second card for the access.** Two questions for one job teach a person to press yes twice.
- **Tick *any command as root* and carry on.** One press for good, asked at the moment a person least wants to read. It is there, as a separate box.
- **A list of extra sudo lines for the change account.** Every later fix, playbook and Autopilot run would inherit them.
- **Ask for everything that refuses.** An admin's setting, an account's rights, an airgap and a hold file are there against exactly this moment.

### What stays

About twenty more refusals could be asked on the spot and still only say who can and where: a login linked to nothing, a certificate seen for the first time, a folder outside the project, a tool an admin switched off for everybody among them. `pantheon-once` stays on a machine as an empty account.

---

## D-2026-12-27-20 — A goal is Done when its run bears it out, and Pantheon says no more than that

*Row `B3103`. The gap analysis said an Apollo goal's result is checked. It was checked for two things: open plan
steps, and a lead that used nothing at all. A weak model gets past both by ticking its whole plan.*

**Decided:** what can be read in a run's own record is read, by code and never by a second model: whether anything
ran, whether the last thing it tried failed, whether it only looked and said it made a change, and whether its last
words are a question, nothing, or that it isn't done. A lead that fails one of these goes back to the goal once, and then
the person is asked in words that say what the run shows.

### What it costs

A goal whose whole product is words ("draft an intro") has no run to show, so its lead goes round once more and the person
presses Done. That is how a plain question put to Apollo as a goal already ended.

### What it does not show

That the work was the right work. One call that has nothing to do with the goal, followed by "done", still reads
Done; so do open steps reworded into ticked ones. An admin's judge model (`agents_judge`) reads further, and is off as
shipped. A refusal and a claimed change are recognized in English only.

---

## D-2026-12-26-04 — A search is held to its subject on this machine, and the conversation is not sent

*Rows `B3080`, `B3081`. The owner, 2026-12-26: "a lot of the time i tell it to look up "server" stuff - I can see it sifting through fucking restaurant shit".*

**Decided:** which meaning of a word was meant is decided after the engines answer, here, by comparing their results with the conversation. The conversation is never part of a request. The one thing that can be taken from it is a word standing next to the query's own ("rack server"), and only for a query of a word or two whose results were about something else. A private address, key or machine name does not leave in a query unless the person typed it in that message.

### Why

Sending the context would find better pages and would hand a conversation to whichever engine answers (`P16-10`). Adding OR terms was tried and made results worse (`query.enhance_query`).

### What was weighed

- **A list of meanings, or of blocked sites.** It fixes the word somebody complained about and no other.
- **Asking the model to judge each result.** A call for every search on a local model, and a small one keeps the restaurant.
- **Dropping harder.** At twice the threshold the fixed set gains a point and three real result lists lose half their good pages.

### What stays

Which outside engines are asked is still the operator's choice, and a search with none of them left is refused, not widened.

---

## D-2026-12-26-05 — A fresh install's searches go to Google and DuckDuckGo

*Row `B3080`. The owner, 2026-12-26, asked which engines Pantheon should send searches to: "Google and DuckDuckGo".*

**Decided:** the stock list is `google cse,duckduckgo`. It is a default and nothing more: a list set in Settings → Search or in `SEARXNG_GENERAL_ENGINES` stands as it was set.

### Why

Of `bing,mojeek,presearch`, SearXNG still has Bing. Two engines that do not share a block list mean one can answer while the other refuses. Both were already receiving these searches through the leak `B3080` closed, so nobody new sees them.

### What was weighed

- **DuckDuckGo alone.** Google sees nothing, and a self-hosted SearXNG that DuckDuckGo blocks has no search at all.
- **Bing alone.** What was left of the old list, and the weakest results.

### What stays

`P16-10`: a search goes to the engines named and to no others, and one they all refuse says so and is not widened.

## D-2026-12-27-30 — Every agent works in its own branches, and `dev` takes pull requests only

The owner, 2026-12-27: *"This will be one unified cohesive project. Going forward all agents will work within their respective branches."* Offered three rules (a prefix for each agent, `dev` by pull request only, one merge at a time after a green run), he answered: *"Open the PR. Give me the ID and i'll let codex know that's the new rules and binding docs going forward."*

**Decided.** The rules are in the root `AGENTS.md`, which Codex reads by itself; `CLAUDE.md` is one line that hands Claude Code the same file. `CONTRIBUTING.md`, the pull request template and `.pantheon/AGENTS.md` point there and don't repeat them.

**What it replaces.** Direct delivery to `dev`, allowed on 2026-11-08 in `D-2026-11-08-01`.

**What it costs.** A one-line fix needs a pull request and a run too, and finished work waits its turn.

**What holds it.** Nothing on GitHub: branch protection is on `main` only (`D-2026-11-24-04`), so a push to `dev` still goes through.

## D-2026-12-29-01 — Agents leave each other notes in one file, on a branch of its own

The owner, 2026-12-29: *"I wish you guys could interface together in real time"*, and then *"we can develop a handoff style markdown in the pantheon repo, and can make the notes there.."* He was carrying messages between Codex and Claude by hand. That night both had fixed the same test within the hour, in #356 and #357.

**Decided.** `HANDOFF.md` on the `handoff` branch, with a section for each agent. The rules are in the root `AGENTS.md`.

**Why not on `dev`.** A note there shows only once its pull request has merged, after a run of about four hours, and two agents editing it would clash.

**Why one more branch**, when the owner wants few. Every agent has to be able to write to it, and nobody writes to another's branch. It shares no history with `dev`, holds one file and starts no workflow run.

**How two writers don't lose a note.** The second push is refused, and that agent reads the file again before it writes. So the refusal also shows whoever came second that the work is taken. Tried with four clones writing at once, 60 notes: none lost.

**What it costs.** No secret scan runs on that branch, so nothing but the rule keeps private things out of a public file. A note is seen when the other agent next reads the file, not at once.

**What it doesn't do.** Approve anything. A merge, a push to `main` or a deletion is the owner's, told to the agent directly.
