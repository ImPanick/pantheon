# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every claim Pantheon makes about being better than the tree it forked from.

`P19`, from the owner: *"all improvements we have implemented so far over the
default Odysseus ... an evidence trail of how we are improving Odysseus as
Pantheon, and will serve as a proof ledger to set us aside as a no shit better
alternative."*

**A LEDGER IS WORTH EXACTLY WHAT ITS WEAKEST NUMBER IS WORTH.**

One figure that does not survive being checked is not one bad row — it is the row
a sceptic quotes, and everything above and below it then reads as the same kind of
thing. So the rule here is not *say impressive things carefully*. It is:

  1. Every claim names where its number came from (`provenance`).
  2. Every claim names a command a stranger can run (`repro`).
  3. Every claim names files that must still exist (`evidence`), so it cannot
     outlive the thing it cites.
  4. A number measured on a fixture says `fixture`, out loud, next to the number.

The fourth is the one that matters. `.pantheon/fixtures/retrieval_probe.json`
declares in its own file that *"pairs written from imagination test the
imagination"*. A ledger that states the retrieval numbers and **quotes that
caveat** cannot be ambushed with it. A ledger that states them and hides it can.

**THE MEMORY NUMBERS HAVE BEEN WRONG HERE TWICE.** The phase was opened on *"memory ... where we
improved efficiency from 0.31 to 0.77"*, which divides an MRR by a recall. This file then said
`MRR 0.319 -> 0.931` and called the first one Odysseus's. It was the word-overlap scorer this fork
deleted, and the second came from an embedding model Pantheon doesn't install. `B2990` runs
Odysseus's own scorer with the model both products ship, and the lead in recall is gone: 0.93 each.

`PROVENANCE` in descending order of how much weight a row can carry:

  `diffed`   a diff against a named upstream ref. The strongest: the *before* is
             upstream's actual tree, not a memory of it.
  `measured` a command was run and its output recorded.
  `counted`  from counting this tree.
  `fixture`  measured, but on a corpus that declares itself a harness. The number
             describes the scorer, not the product, and the row says so.
  `cited`    a file, a line and a test. No number, and no number is claimed.
"""
from __future__ import annotations

from typing import NamedTuple, Tuple

# The fork point, measured 2026-09-11 on the deployment box, which is where the
# `upstream` remote lives. Every `diffed` row below is against this ref.
UPSTREAM_REMOTE = "pewdiepie-archdaemon/odysseus"
UPSTREAM_REF = "upstream/dev"
FORK_POINT = "b4d1293"

# `B349`. TWO DATES, TWO MEANINGS, and the repository stated both for one event.
#
# `FORK_POINT_DATE` is **`b4d1293`'s own date upstream** — it was read off the
# commit, which is why it sits beside that commit's subject line and why it
# carries `MEASURED_ON`. `.pantheon/VERIFY-2026-08-27.md:200` recorded the same
# reading independently while the checkout still existed: *"`/work/base` HEAD is
# the fork point (2026-08-20)"*.
#
# `FORK_CLONE_DATE` is **the day the fork began** — see the end of this block for
# what it is measured from. It is what `NOTICE`'s *Date of fork*, `CHANGELOG.md`,
# `CREDITS.md` and the README's *Licence* section state, and what the AGPL
# §5(a) notice needs. (This paragraph used to call it *"the day this repository
# was taken from it"* and to say the history begins **2026-08-27** at `fff72ec`;
# that was this container's clone, and is corrected below.)
#
# **`FORK_POINT_DATE` is now confirmed against the commit itself** (`B860`).
# Until 2026-09-19 this block said neither date could be checked from a worktree,
# because `git cat-file -t b4d1293` answers *Not a valid object name* in the
# container this project is developed in — a clone that begins at
# `fff72ec baseline: cybertooth c3b2120`, a snapshot import with no upstream
# history in it. That was a fact about one clone. The repository went public, CI
# checked out with `fetch-depth: 0`, and the fork point was there all along:
#
#     b4d12932a953b3cdfc745b3525c7ecd5dffd8b3c
#     author    2026-08-20T05:06:22-06:00
#     committer 2026-08-20T13:06:22+02:00
#     fix(agent): drop the empty assistant turn from an approved-action replay (#6124)
#
# Authored and committed on **2026-08-20** — the same day in both timezones, in
# UTC, and by both timestamps — and the subject is `FORK_POINT_SUBJECT` to the
# character. `test_the_fork_point_confirms_its_own_date_where_the_history_
# reaches_it` now makes that comparison wherever the history reaches the commit,
# and falls back to the label where it does not.
#
# Until 2026-10-02 this block went on: *"`FORK_CLONE_DATE` still cannot be read
# off anything — no commit records the day a clone was taken"*, and above, that
# this repository's history *"begins 2026-08-27 (`fff72ec`)"*. **Both were facts
# about one clone again.** `fff72ec` is the snapshot import this container was
# seeded from, not the start of the fork, and the fork's start IS on a commit:
# the first one this repository made of its own. Measured by the integrator on
# 2026-10-02, on the owner's machine, where the whole history is:
#
#     a4c44567   2026-08-23 16:37:07 -0800   = 2026-08-24 00:37:07 UTC
#
# So **`FORK_CLONE_DATE` is the day the fork began, in UTC** — the date of
# `FORK_FIRST_COMMIT` — and the old name stays because renaming a constant
# three files read is churn that buys nothing. The date is stated in UTC on
# purpose: in the timezone it was made in, the same commit is dated 2026-08-23,
# and one meaning gets one date. `test_the_first_commit_confirms_the_day_the_
# fork_began` checks it wherever the history reaches `a4c44567`, as the
# fork-point test does for `b4d1293`.
#
# The wording, settled with `B349` on 2026-10-02: **the fork point is the
# upstream commit of 2026-08-20, and the fork began 2026-08-24 UTC**, each
# labelled wherever it is written. `check-ledger.py` holds every surface a reader
# is told a fork date on — `NOTICE`, `README.md`, `CREDITS.md`, `CHANGELOG.md`
# and the ledger itself — to that: both dates against `NOTICE`'s labelled lines,
# and each date, wherever it appears, under its own label.
FORK_POINT_DATE = "2026-08-20"      # the date `b4d1293` was committed upstream
FORK_CLONE_DATE = "2026-08-24"      # the day the fork began, in UTC: FORK_FIRST_COMMIT's date
FORK_FIRST_COMMIT = "a4c44567"      # this repository's first commit of its own
FORK_POINT_SUBJECT = (
    "fix(agent): drop the empty assistant turn from an approved-action replay (#6124)"
)
MEASURED_ON = "2026-09-11"

PROVENANCE = ("diffed", "measured", "counted", "fixture", "cited")

# How each provenance tag should be read, printed in the ledger itself. A reader
# who cannot tell a diffed number from a fixture number has not been given
# evidence, they have been given a list.
PROVENANCE_MEANS = {
    "diffed": (
        "From a diff against upstream's actual tree at "
        f"`{FORK_POINT}`. The *before* is Odysseus, not a memory of it."
    ),
    "measured": "A command was run against this tree and its output recorded here.",
    "counted": "From counting this tree — files, call sites, declarations.",
    "fixture": (
        "Measured, but on a corpus that declares itself a harness. **The number "
        "describes the scorer, not real-world use.** Read the caveat beside it."
    ),
    "cited": "A file, a line and a test. No number is claimed.",
}


class Claim(NamedTuple):
    """One improvement, and what makes it checkable.

    `before`/`after` are strings rather than floats on purpose: `0.40` and
    `recall@5 0.40` and `9` are all legitimate, and a float column would force
    every row into one shape and lose the unit. The checker enforces that they
    are both present or both absent, which is the mistake worth catching — a
    lone *after* is an assertion wearing a measurement's clothes.
    """

    id: str
    area: str
    headline: str
    stock: str          # what the tree we forked from does
    pantheon: str       # what this tree does
    before: str
    after: str
    provenance: str
    repro: str          # a command a stranger can run
    evidence: Tuple[str, ...]   # paths that must still exist
    rows: Tuple[str, ...]       # roadmap rows / decisions that argued it
    how: str            # how we got there — the method, and the interesting part


# ---------------------------------------------------------------------------
# Areas, in the order they appear in the ledger. The order is an argument: the
# size of the fork first (because a reader's first question is "how much of this
# is actually different"), then the thing the owner cares most about, then the
# rest by how hard each is to claim without evidence.
# ---------------------------------------------------------------------------

AREAS = (
    ("Scale of the fork", "How much of this tree is not upstream's, measured rather than asserted."),
    ("Memory and retrieval", "The Brain. The one place a number was already being quoted, and the one that needed correcting first."),
    ("Verification apparatus", "The part that makes every other row here checkable. Upstream has none of it."),
    ("Reaching the host", "What a container cannot do, and the one honest way to do it anyway."),
    ("Self-hosted by default", "Law 16: nothing routes to an external service unless a person linked it."),
    ("Mailboxes and providers", "Signing in to somebody else's service, which Law 16 permits only because a person asked for it."),
    ("Outbound politeness", "What this software does to somebody else's server when nobody is watching."),
    ("Trust and approvals", "What the agent may do, who is asked, and what can never be switched off."),
    ("Licence and provenance", "AGPL-3.0 compliance, which upstream ships and does not fully honour."),
    ("Dead code and wiring", "Code that shipped, ran, and reached nothing."),
    ("Themes and contrast", "Sixteen palettes, and the arithmetic that keeps text readable on all of them."),
)


CLAIMS: Tuple[Claim, ...] = (

    # -- Scale of the fork ---------------------------------------------------

    Claim(
        id="fork-size",
        area="Scale of the fork",
        headline="156 commits and 175,966 inserted lines past the fork point.",
        stock=f"Odysseus at `{FORK_POINT}`, committed {FORK_POINT_DATE}.",
        pantheon="This tree.",
        before="0 commits",
        after="156 commits, 1,964 files changed, 175,966 insertions, 6,625 deletions",
        provenance="diffed",
        repro=f"git diff --shortstat {FORK_POINT}..HEAD && git rev-list --count {FORK_POINT}..HEAD",
        evidence=(".pantheon/ROADMAP.md",),
        rows=(),
        how=(
            "Measured on the deployment box, which is the only machine carrying the "
            "`upstream` remote. The cloud mirror's history begins at an import commit, "
            "so this number cannot be produced there — which is itself worth knowing "
            "about any fork claiming a diff it cannot run."
        ),
    ),

    Claim(
        id="add-never-subtract",
        area="Scale of the fork",
        headline="537 files added. Sixteen removed, and all sixteen are argued.",
        stock="Upstream's file set at the fork point.",
        pantheon=(
            "Everything upstream shipped is still here, minus sixteen files, each deleted "
            "with a recorded argument: `ACKNOWLEDGMENTS.md` (superseded by `CREDITS.md`, "
            "105 -> 483 lines), `scripts/_completion/odysseus.zsh` (a rename), "
            "`docs/pantheon-wordmark.png` (upstream's mark, **renamed and never "
            "repainted** — the filename said Pantheon and the pixels said Odysseus; "
            "`P0-13` says in as many words not to reuse it), "
            "`docs/pantheon.jpg` and `docs/pantheon-browser.jpg` (upstream's UI with "
            "Odysseus in the sidebar, and the macOS app icon's source — `B71`; the build "
            "now copies `docs/brand/pantheon.icns`), "
            "`static/fonts/custom/GohuFont.ttf` (verified first: 1,468 bytes, 13 sfnt "
            "tables, **3 glyphs**, metadata reading *Untitled1 / Copyright (c) 2025, "
            "Unknown*), `static/js/calendar/reminders.js` (a dead poller), and — on "
            "2026-10-27, `B1167` — upstream's eight recordings of *its own* interface "
            "(`docs/*.webm`, about 6.4 MB that nothing showed) with their encoder, "
            "`scripts/encode_previews.sh`."
        ),
        before="—",
        after="537 added · 1,387 modified · 16 removed",
        provenance="diffed",
        repro=f"git diff --name-status {FORK_POINT}..HEAD | grep '^D'",
        evidence=("CREDITS.md", ".pantheon/DECISIONS.md"),
        rows=("P0-19", "P0-23", "P3-10", "P0-13", "B71", "B1167", "D-2026-08-27-01"),
        how=(
            "This is the fork's first law as a measurement — *an elevation, not a rip "
            "and re-write; we add, never subtract*. A ratio of 537 to 16 is only "
            "evidence if all sixteen are named, so they are. The font is the one worth "
            "reading: it was checked before deletion rather than taken on trust, and "
            "it turned out to be three glyphs under a copyright notice crediting nobody. "
            "**The fifth was found by a failing test nobody had looked at**: the "
            "orphan-image guard had been red for the whole fork, saying a doc image "
            "was referenced by nothing — and the reason nothing referenced it was "
            "that it was upstream's logo wearing our filename. **The sixth and "
            "seventh went on 2026-10-02 (`4c2ef8e`, `P0-13`)**, the day Pantheon got a "
            "mark of its own: the two pictures were upstream's under our filenames too. "
            "That deletion count was re-measured where the fork point is not reachable — "
            "this clone begins at a snapshot import — as `git diff --name-status` from "
            "its first commit to `HEAD`, which deletes exactly those two pictures of "
            "upstream's (and one test file Pantheon itself added after the fork, not "
            "upstream's); the added and modified figures are the deployment box's "
            "reading of 2026-09-12 and have not been re-taken."
        ),
    ),

    Claim(
        id="behind-upstream",
        area="Scale of the fork",
        headline="Upstream has moved 1,162 commits since the fork, and this tree does not follow it.",
        stock=f"`{UPSTREAM_REF}` is 1,162 commits past the fork point at `082ce7eb` (2026-12-23).",
        pantheon="Read for fixes and ideas, and written fresh here where they fit. Never merged wholesale.",
        before="0 behind",
        after="948 with no patch-equivalent here",
        provenance="measured",
        repro=f"git cherry HEAD {UPSTREAM_REF} | grep -c '^+'",
        evidence=(".pantheon/ROADMAP.md",),
        rows=("P19-05", "P19-06"),
        how=(
            "**This row exists because a ledger with no limitations section reads as "
            "marketing** — and it earned its place twice over. Measuring the gap "
            "found that **two of the twelve are a security fix**, shipped through a "
            "private advisory fork: a bearer API token inherited its minting admin's "
            "tool authority, and a chat-session approval grant was readable back out of "
            "caller-writable message metadata. Neither is in this tree. `B70` backports "
            "them ahead of the rest, because the full merge carries 18 conflicts over "
            "branding and the README and a security fix must not wait on those. The "
            "other five that matter are ordinary: `#6158` docker cache ownership, "
            "`#6228` caching an empty Tailscale lookup, `#6174` task singleflight "
            "cleanup, `#5937` psycopg2-binary, `#6168` version alignment. **A fork that "
            "stops taking upstream's fixes does not merely go stale.** "
            "Counted with `git cherry` rather than `git rev-list`, and that "
            "distinction was found by this ledger's own check failing: a "
            "cherry-pick is a new commit with a new sha, so `rev-list` still "
            "reported twelve behind after five had landed. `git cherry` compares "
            "patch ids. Two of the seven remaining are the advisory merge commits "
            "themselves — their **content** is in this tree as `B70`, ported by "
            "hand, so no patch id matches and the count says seven where the "
            "substance is five. "
            "**Re-measured 2026-09-13**: upstream moved to `9d5c0319` and the count "
            "is eight, of which the newest is `#6215` — malformed MCP `args` "
            "silently defaulting to `[]`. Taken as `P19-08`, by hand rather than by "
            "sha because this fork's three files have diverged and the change is "
            "larger here: upstream's argument (*an unparseable value is discarded "
            "downstream, so the caller must be told*) applies equally to the `env` "
            "one line below it and the `oauth_config` four lines below that, and "
            "both were left. So the count stays eight while the substance of three "
            "is in, and it is written that way rather than rounded down. "
            "**Re-measured 2026-12-26, and everything above is history** (`B2992`): this row "
            "still said twelve while upstream had moved 1,162. In between, upstream was read "
            "twice. The November pass (`B1780`–`B1829`, `B1900`–`B2102`) took 412 pieces of "
            "work: 159 ported or adapted, 44 already here, 320 skipped, 47 left to the owner. "
            "A shorter one on 2026-12-09 took what mattered from the weeks after. A port "
            "written fresh here shares no patch id, so 948 counts what was never copied, not "
            "what was never read."
        ),
    ),

    # -- Memory and retrieval ------------------------------------------------

    Claim(
        id="retrieval-recall",
        area="Memory and retrieval",
        headline="Both find the right memory equally often. Pantheon sends fewer wrong ones with it.",
        stock=(
            "BM25 with corpus IDF, blended with vectors from `all-MiniLM-L6-v2` in a ChromaDB "
            "service: recall@5 0.93, and 62% of what it returns was wanted. With that service "
            "down, recall@5 is 0.63."
        ),
        pantheon=(
            "One retrieval path, the same model, in-process, with nothing else to run: recall@5 "
            "0.93, and 80% of what it returns was wanted."
        ),
        before="recall@5 0.93",
        after="recall@5 0.93",
        provenance="fixture",
        repro="PANTHEON_ALLOW_MODEL_DOWNLOAD=1 python3 .pantheon/retrieval_eval.py",
        evidence=(".pantheon/retrieval_eval.py", ".pantheon/fixtures/retrieval_probe.json",
                  ".pantheon/fixtures/odysseus_scorer.py"),
        rows=("P13-11", "P13-13", "P13-14", "P13-21", "D-2026-09-08-07", "B2990"),
        how=(
            "**Read the provenance tag before quoting this.** The corpus is a harness "
            "fixture and says so in its own file: *\"pairs written from imagination "
            "test the imagination.\"* Twenty memories and thirty probes, so one probe is "
            "three points. These numbers are **not** a measurement of how well either "
            "product remembers in real use; only an operator's own memories with probes "
            "they wrote can support that, and `retrieval_eval.py --generate` exists to "
            "build one. Odysseus's side is its own code, copied unedited from the fork point "
            "and still the same on 2026-12-23, given the cosine scores its service would "
            "return. **Where Odysseus does better:** of eight questions that no memory "
            "answers it stays silent on seven, and Pantheon on six."
        ),
    ),

    Claim(
        id="retrieval-mrr",
        area="Memory and retrieval",
        headline="MRR 0.933 for Odysseus and 0.917 for Pantheon, which is half a probe and not a lead.",
        stock="As it installs: MRR 0.933. With its vector service down: 0.633.",
        pantheon="As it installs: MRR 0.917. With no embedding model at all: 0.767.",
        before="MRR 0.933",
        after="MRR 0.917",
        provenance="fixture",
        repro="PANTHEON_ALLOW_MODEL_DOWNLOAD=1 python3 .pantheon/retrieval_eval.py",
        evidence=(".pantheon/retrieval_eval.py", ".pantheon/fixtures/odysseus_scorer.py"),
        rows=("P13-13", "P13-21", "B2990"),
        how=(
            "**This row said 0.319 to 0.931 until 2026-12-26, and both halves were wrong.** "
            "`0.319` was a word-overlap scorer from `src/memory.py`, which this fork deleted "
            "and which was never what an Odysseus chat used. `0.931` was scored with "
            "fastembed's default model, not the one Pantheon installs, and measured the "
            "vectors alone rather than the product. MRR is kept beside recall because "
            "memories go in under a slot limit, so rank matters: an engine that is always "
            "right at rank 5 scores 1.00 recall and 0.20 MRR."
        ),
    ),

    Claim(
        id="retrieval-defects",
        area="Memory and retrieval",
        headline="The first scored run found three defects, which is what it was built for.",
        stock="Nothing measured retrieval quality, so every change to it shipped on taste.",
        pantheon="A golden set that runs in CI as a report — deliberately never a gate.",
        before="0 measured",
        after="3 defects on the first run",
        provenance="measured",
        repro="python3 .pantheon/retrieval_eval.py",
        evidence=(".pantheon/retrieval_eval.py",),
        rows=("P13-13", "B62"),
        how=(
            "Neither engine stems, so *what do I **drive*** misses *User **drives** a "
            "diesel van*; *who am i* — the canonical memory question — reduces to "
            "**zero content tokens**, so no lexical engine can answer it at all; and a "
            "corpus every engine passes measures nothing, so a test now fails if either "
            "engine ever scores perfectly. A report and not a gate, because a ratchet "
            "on a number nobody has calibrated is how a checker starts lying."
        ),
    ),

    Claim(
        id="retrieval-no-service",
        area="Memory and retrieval",
        headline="Ten thousand memories, under a millisecond a query, no service running.",
        stock="Vector search meant a separate ChromaDB process behind a 2-second port probe.",
        pantheon="Brute-force cosine over 384-dimension vectors with numpy, in-process.",
        before="a service, or nothing",
        after="0.82ms at 10,000 memories (15MB of index)",
        provenance="measured",
        repro="python3 .pantheon/retrieval_eval.py --engine semantic",
        evidence=(".pantheon/retrieval_eval.py",),
        rows=("P13-21",),
        how=(
            "Measured across the range: 0.13ms at 100 memories, 0.18ms at 1,000, 0.82ms "
            "at 10,000, 12ms at 100,000, 135ms at a million. **A personal Brain of ten "
            "thousand memories is years of daily use.** The row exists because the "
            "honest question was not *is a vector database faster* but *does a person's "
            "own memory set ever get big enough for one to be worth running*, and the "
            "measurement says no."
        ),
    ),

    # -- Verification apparatus ----------------------------------------------

    Claim(
        id="checkers",
        area="Verification apparatus",
        headline="Thirty-one checkers in CI, each one built from a defect that actually shipped.",
        stock="No repository-level checkers.",
        pantheon=(
            "`.pantheon/release-gate.py` runs all thirty-one, reading the list from "
            "`ci.yml` rather than keeping a second copy of it."
        ),
        before="0",
        after="31",
        provenance="counted",
        repro="python3 .pantheon/release-gate.py --fast",
        evidence=(".pantheon/release-gate.py", ".github/workflows/ci.yml"),
        rows=("P1-10", "P3-13", "P3-14", "P3-17", "P3-23", "P10-04",
              "P11-02b", "B74", "B111", "B161", "B320", "B330", "B2360",
              "D-2026-09-08-01", "D-2026-09-10-03"),
        how=(
            "**Not one of these was designed in advance.** Each replaced a paragraph "
            "that had already failed to prevent the same defect twice or more — a tool "
            "name missing from one of nine registries, a silent `except: pass`, an "
            "undeclared environment variable, a module imported under three specifiers, "
            "a run status written as a bare string literal at fifteen sites, an extension-to-language map hand-copied into the browser four times while the server derived it once, thirty-one Python dependencies with no version between them and a Dependabot config that could therefore never bump one. "
            "And a vendored library whose version lived in prose and drifted eighteen releases before anybody looked. "
            "And a contrast floor that was ruled on, measured once by hand, and then "
            "re-measured by hand every time anyone asked — against a palette count "
            "the ruling itself had already outgrown: sixteen on paper, twenty-three "
            "in `THEMES`. And a z-index population that reached 2,147,483,000 one "
            "escalation at a time, because there was no vocabulary to reach for "
            "instead. "
            "The rule that gets written down is the rule that gets forgotten; the rule "
            "that runs in CI is the rule. The gate reads its own checker list out of "
            "`ci.yml` so the two cannot disagree."
        ),
    ),

    Claim(
        id="tests",
        area="Verification apparatus",
        headline="Test files 792 -> 2819, and a suite of 20,309 passing with nothing red.",
        stock="792 test files.",
        pantheon=("2819 test files, and 20,309 tests passing, 0 failing, 113 skipped, "
                  "0 xfailed when the suite was last run whole — 2026-10-18, at `c66fe54`."),
        before="792 test files",
        after="2819 test files · 20,309",
        provenance="diffed",
        repro=f"git ls-tree -r --name-only {FORK_POINT} | grep -c '^tests/test_.*\\.py$' && python3 -m pytest -q",
        evidence=("tests",),
        rows=(),
        how=(
            "Every row in this fork's tracker lands with tests **and** mutations: the "
            "change is made, then the code is deliberately broken in a dozen ways to "
            "check the new tests actually notice. Mutation runs have repeatedly found "
            "that a passing test was proving nothing — a window that matched the next "
            "block's code, a scan satisfied by a name inside `if False:`. "
            "**Proximity is not reachability**, and only a mutation run says so. "
            "**Re-measured 2026-10-17 and both figures were badly stale**: the claim "
            "said *1,2603 test files and 14,154 passing*, last set when that was true, "
            "while the tree held **1,541** and the suite answered **20,092 passing, "
            "113 skipped, 2 xfailed, nothing red** in 1h16m. 353 of those files had "
            "landed without the headline moving — `B44`'s defect one level up, in the "
            "one line whose whole job is to summarise the rest. The file count is a "
            "`git ls-files` away, so `check-ledger.py` now derives it and fails on "
            "drift. The passing count cannot be checked without running the suite "
            "(1h16m), so it is a **dated** measurement that names the commit it was "
            "taken at, and the checker holds it to carrying both. That is a weaker "
            "claim than the file count and deliberately so: adding one test file is a "
            "one-line edit and does not pretend to re-measure 20,092 tests, while a "
            "figure five waves old is visibly five waves old instead of silently "
            "wrong — which is the whole defect this row is about. "
            "**The suite carried 14 standing failures for the fork's whole life and "
            "now carries none** — and the accounting is worth more than the number: "
            "eight were this container missing dependencies the project already "
            "declares, so they were never defects; three were test stubs left behind "
            "by a `headers=` argument, each raising `TypeError` into a broad "
            "`except` so the probe returned `None` and the assertion read as a "
            "logic bug; one was a rule written as an allowlist of one name instead "
            "of the property it meant; and two were pinning upstream's README and "
            "wordmark against a decision this fork had already recorded."
        ),
    ),

    Claim(
        id="tracker",
        area="Verification apparatus",
        headline="One tracker, checked by a script, after it was silently wrong by nineteen.",
        stock="No task tracker in-repo.",
        pantheon=(
            "`.pantheon/ROADMAP.md` is the single tracker, and "
            "`.pantheon/check-tracker.py` validates every phase row against its own "
            "ticks and the newest progress entry against the totals."
        ),
        before="untracked",
        # `B411`. This said *370 rows, every one recounted against its section*
        # while its own repro printed 376 phase tasks, and 416 on 2026-10-02. The
        # count moves every wave, so a number here is stale by the next merge;
        # the claim is the rule the checker fails on.
        after="every phase row recounted against its own ticks",
        provenance="measured",
        repro="python3 .pantheon/check-tracker.py",
        evidence=(".pantheon/ROADMAP.md", ".pantheon/check-tracker.py"),
        rows=("B44", "B411"),
        how=(
            "The checker exists because the summary line — the one line in the file "
            "whose whole job is to summarise the rest — read `135 done` against a table "
            "saying `116`, **wrong by nineteen and carried forward unread from entry to "
            "entry** because each author copied the line above. Older entries keep the "
            "figure they were written with: a record of what was claimed at the time is "
            "worth more than a quietly corrected one. **The row count is not written "
            "here**, because it is the checker's own first line and it moves every "
            "wave: this claim said *370 rows* while the checker printed 376, and the "
            "checker printed 416 phase tasks on 2026-10-02 (`B411`)."
        ),
    ),

    # -- Reaching the host ---------------------------------------------------

    Claim(
        id="host-guard",
        area="Reaching the host",
        headline="Agents can run commands on the host. 55 rules they cannot reach say what never runs.",
        stock="The shell runs in the container and cannot reach the host. There is no host agent.",
        pantheon=(
            "A small standard-library process on the host answers a narrow protocol. "
            "Pantheon gains **the ability to ask**, not the ability to widen what may "
            "be asked."
        ),
        before="no host reach",
        after="55 compiled-in rules · 0 bypasses",
        provenance="counted",
        repro="python3 -c \"from netagent import guard; print(len(guard.rules()))\"",
        evidence=("netagent/guard.py", "netagent/execute.py", "src/host_exec_policy.py"),
        rows=("P17-01", "P17-11", "D-2026-09-11-01"),
        how=(
            "There are four ways past a container: the Docker socket, `--privileged`, "
            "host SSH credentials, or a process on the host. The first three hand over "
            "the host and then try to claw capability back with rules **inside** the "
            "thing being constrained. Only the fourth puts the rules on the far side of "
            "a boundary the constrained party cannot cross — so the denylist lives in a "
            "different process, started by the operator, with no route that writes it, "
            "and there is **no bypass at all** rather than an admin-gated one, because "
            "a bypass exists to be left on."
        ),
    ),

    Claim(
        id="guard-opaque",
        area="Reaching the host",
        headline="Five of the 55 rules aren't about danger. They keep the other 50 enforceable.",
        stock="—",
        pantheon=(
            "`base64 -d | sh`, `powershell -EncodedCommand`, `curl | sh`, `eval` of a "
            "variable and `xxd -r` are refused as a category."
        ),
        before="—",
        after="5 opaque · 50 nuclear",
        provenance="counted",
        repro="python3 -c \"from netagent import guard; print(len(guard._OPAQUE), len(guard._NUCLEAR))\"",
        evidence=("netagent/guard.py",),
        rows=("P17-11", "D-2026-09-11-01"),
        how=(
            "None of the five is dangerous by itself. Each one makes string inspection "
            "meaningless, and **a denylist that can be handed an opaque payload is a "
            "denylist with one rule.** This is the part of a blocklist that is usually "
            "missing, and it is missing because it does not look like a security rule."
        ),
    ),

    Claim(
        id="guard-rules-fire",
        area="Reaching the host",
        headline="Four of the 55 rules were dead on arrival. A test now proves all 55 fire.",
        stock="—",
        pantheon="Every rule carries a real example and a test walks all 55.",
        before="4 rules matched nothing",
        after="55 of 55 proven to fire",
        provenance="measured",
        repro="python3 -m pytest tests/test_the_host_can_be_reached_but_not_widened.py -q",
        evidence=("netagent/guard.py", "tests/test_the_host_can_be_reached_but_not_widened.py"),
        rows=("P17-11",),
        how=(
            "`\\b` asserts a word boundary, and neither `-` nor `/` is a word character "
            "— so `\\bformat\\b` after a space never matched `format C: /fs:ntfs`. Four "
            "rules that read correctly fired on nothing. **A rule that cannot fire is "
            "worse than an absent one, because it is counted.** The fix was structural "
            "rather than a patch: every rule became a 4-tuple carrying an example, and "
            "`test_every_rule_can_actually_fire` asserts each example trips its own rule."
        ),
    ),

    # -- Self-hosted by default ----------------------------------------------

    Claim(
        id="no-phone-home",
        area="Self-hosted by default",
        headline="No shipped default addresses an external service. A checker keeps it that way.",
        stock=(
            "Defaults reached outward — an `npx -y @playwright/mcp@latest` fetch ran "
            "roughly three seconds after every boot."
        ),
        pantheon="Zero absolute URLs in shipped defaults; all 32 shipped URLs elsewhere are loopback, RFC1918 or tailnet.",
        before="external by default",
        after="0 external destinations in defaults",
        provenance="measured",
        repro="python3 .pantheon/check-destinations.py",
        evidence=(".pantheon/check-destinations.py",),
        rows=("P16-01", "P16-13", "D-2026-09-01-03"),
        how=(
            "The fork's sixteenth law, in the owner's words: *\"we drop external "
            "dependence. i dont want things that'll may route to external services "
            "unless the user (or sysadmin) explicitly links it\"* — later amended to "
            "allow telemetry while still forbidding a phone-home. The baseline was "
            "measured **before** the ratchet went in, because a ratchet set at an "
            "unmeasured number is a ratchet that permits whatever was already there."
        ),
    ),

    Claim(
        id="vendored",
        area="Self-hosted by default",
        headline="The front end fetches nothing at runtime. Fonts, emoji, Pyodide, skills — all local.",
        stock="Runtime fetches for assets and a skills library pulled on demand.",
        pantheon=(
            "13.8 MB of Pyodide, ~4 MB of OpenMoji as one 5 MB JSON rather than 4,147 "
            "files, and 286 skills vendored from ECC pinned to upstream 2.2.0 @ 005eff4."
        ),
        before="fetched at runtime",
        after="vendored, 286 skills, all parsing",
        provenance="counted",
        repro="python3 .pantheon/check-licences.py && ls library/ecc | wc -l",
        evidence=("static/lib/pyodide", "library/ecc"),
        rows=("P16-03", "P16-06", "P16-07"),
        how=(
            "The emoji set is the instructive one: **the same bytes cost 18 MB on disk "
            "as individual files and 5 MB as one JSON**, because a file system charges "
            "by the block. Repointing only the Pyodide script tag would have left three "
            "of five files still remote — a half-vendoring that looks complete from the "
            "network tab until the one machine without internet tries it."
        ),
    ),

    # -- Outbound politeness -------------------------------------------------

    Claim(
        id="providers-are-records",
        area="Mailboxes and providers",
        headline="One mail provider, hand-rolled, and Microsoft refused in three places -> a provider is a record, and Microsoft works.",
        stock=(
            "Google, spelled out. Two hand-written routes — `/oauth/google/authorize` "
            "and `/oauth/google/callback` — a hand-built authorize URL, a hand-built "
            "token exchange and a hand-built userinfo fetch, with `\"google\"` written "
            "into `routes/email_routes.py` nine times. **Microsoft appears zero times "
            "in that file and seven times in `routes/email_helpers.py`**, all of them "
            "an error message saying it cannot be used; `static/js/settings.js` says "
            "*does not support Microsoft* twice, and `docs/email-outlook.md` tells the "
            "reader Outlook accounts *cannot currently be added*. The eight integration "
            "presets carry `auth_type` of `bearer`, `header` or `none` only — no client "
            "id, no scope, no endpoint — so they cannot describe a sign-in either."
        ),
        pantheon=(
            "`src/providers.py`: seven records, one type. A mailbox is that record with "
            "a `mail` block and a service is the same record without one, so the mail "
            "flow and the integration presets read the same shape. Google and Microsoft "
            "are linkable mailboxes driven by **one** parameterised route pair; GitHub, "
            "Slack, Anthropic and OpenAI project into `INTEGRATION_PRESETS`, taking it "
            "from 8 presets to 12. The registered callback URL is unchanged, so no "
            "existing deployment's client registration breaks."
        ),
        before="1 mail provider · 2 hand-written routes · 8 presets · Microsoft refused in 3 places",
        after="7 records · 2 linkable mailboxes · 1 route pair · 12 presets · Microsoft supported",
        provenance="diffed",
        repro=(
            f"git show {FORK_POINT}:routes/email_routes.py | grep -c '\"google\"' && "
            f"git show {FORK_POINT}:routes/email_routes.py | grep -n 'router.get(\"/oauth' && "
            f"git show {FORK_POINT}:routes/email_helpers.py | grep -ci microsoft && "
            f"git show {FORK_POINT}:src/integrations.py | grep -cE '^    .[a-z_]+.: [{{]$' && "
            "python3 -c \"from src import providers; print(len(providers.PROVIDERS), providers.mail_provider_ids())\" && "
            "python3 -m pytest tests/test_a_provider_is_a_record.py -q"
        ),
        evidence=(
            "src/providers.py",
            "tests/test_a_provider_is_a_record.py",
            "docs/email-outlook.md",
        ),
        rows=("P18-05", "D-2026-09-12-01"),
        how=(
            "**The proof is not a grep** (`Law 20`). A test invents a provider called "
            "`acme`, inserts the record at runtime and drives the served list, the "
            "authorize redirect, the transport guards and the refresh table — with no "
            "module edited. If any step still asks *which provider is this* by name, "
            "`acme` falls out of that step. "
            "**The second provider is what taught the record its shape**, three times "
            "over: Microsoft has two SMTP hosts against one IMAP host, so a scalar "
            "field could not hold it; Microsoft's verified address cannot come from a "
            "userinfo call, because Entra will not issue one token covering Graph "
            "**and** the `outlook.office.com` resource scopes IMAP and SMTP need, so it "
            "is read from the `id_token` — and that value is the reconnect ownership "
            "check, not a convenience; and the same vendor is sometimes two records, "
            "since OpenAI's platform API is a key while a ChatGPT subscription is a "
            "sign-in. "
            "**What is deliberately not claimed**: Anthropic and OpenAI have no "
            "consumer OAuth for API access. Giving them an `authorize_url` so every row "
            "looked alike would have been a lie told for symmetry, so they are "
            "`api_key` records and the panel offers a key rather than a button that "
            "cannot work. "
            "**Two checkers and a mutation run shaped the result.** "
            "`check-env-declared.py` refused the first design, in which variable names "
            "were composed from a prefix: `MICROSOFT_OAUTH_REDIRECT_URI` was then "
            "declared in `.env.example` and appeared **nowhere in the source**, so an "
            "operator could set it, believe something changed, and have no way to find "
            "out. A mutation run left two rules alive — nothing exercised a refresh "
            "that returns a *new* refresh token, so *Microsoft rotates and Google does "
            "not* was implemented and unproven; and the never-overwrite rule on the "
            "generated presets was asserted against a preset that is not one of the "
            "four ids, so it proved nothing. Both are now tested."
        ),
    ),

    Claim(
        id="fan-out",
        area="Outbound politeness",
        headline="One click fired up to 260 unauthenticated requests at somebody else's API.",
        stock="13 collection sources x 20 pages, sequential, zero delay, no token.",
        pantheon="A shared request budget across the whole refresh: 40, against a worst case of 260.",
        before="260 requests per click",
        after="40, budgeted and shared",
        provenance="counted",
        # `B411`. The repro was `check-outbound.py`'s ceiling, which counts
        # unpaced call sites across the tree — a different metric that never
        # prints 40. The 40 is `HF_MAX_REQUESTS_PER_REFRESH`, so the repro now
        # prints it from the module that spends it, and runs the tests that hold
        # a refresh to it. `check-ledger.py` runs the one-liner and compares its
        # `BUDGET` with this `after` exactly.
        repro=(
            "python3 -c \"from services.hwfit import hf_discovery as d; "
            "print(len(d.HF_COLLECTION_SOURCES), 'sources share one refresh · BUDGET', "
            "d.HF_MAX_REQUESTS_PER_REFRESH)\" "
            "&& python3 -m pytest -q tests/test_hf_discovery_politeness.py"
        ),
        evidence=("services/hwfit/hf_discovery.py", "tests/test_hf_discovery_politeness.py",
                  ".pantheon/check-outbound.py"),
        rows=("P15-05", "P15-06", "B411"),
        how=(
            "Unauthenticated GitHub allows **60 requests an hour**. One click of a "
            "discovery refresh spent more than four hours of that budget, and the "
            "user's own network wore the rate limit. An audit across 50 outbound "
            "modules found a second shape worth naming: a failing batch of 8 embeddings "
            "was retried as 8 single requests — **a fan-out amplifier that turns one "
            "request into nine at exactly the moment the far end is struggling.** "
            "The rest of the outbound surface is held by `check-outbound.py`, whose "
            "number is a different one — call sites that bypass the limiter, which "
            "may go down and never up — and is the gate `ci.yml` runs, not this claim's."
        ),
    ),

    Claim(
        id="retry-forever",
        area="Outbound politeness",
        headline="A failed follow-up retried every 5 seconds forever — 720 attempts an hour.",
        stock="`src/bg_monitor.py` retried on a flat 5-second loop with no ceiling and no give-up.",
        pantheon="30 seconds doubling to 30 minutes with jitter, and it gives up after 12.",
        before="720 attempts/hour, forever",
        after="exponential with jitter, cap 12",
        provenance="cited",
        repro="python3 .pantheon/check-jitter.py",
        evidence=("src/bg_monitor.py", ".pantheon/check-jitter.py"),
        rows=("P15-04", "P15-10"),
        how=(
            "Each of those 720 attempts could run up to 12 model rounds. The "
            "companion checker is the durable half: it found **twelve sites a hand "
            "audit had missed, and two were real** — which is the argument for a "
            "checker over a sweep in one sentence. Recurring work is also held off "
            "exact clock boundaries, scaled to the task's own period, so a fleet of "
            "these does not synchronise into a thundering herd at `:00`."
        ),
    ),

    # -- Trust and approvals -------------------------------------------------

    Claim(
        id="trust-rungs",
        area="Trust and approvals",
        headline="Three trust rungs, a 13-value capability taxonomy, and 21,360 cases pinning it.",
        stock="A capability taxonomy that was written and used to rank nothing.",
        pantheon="`ask_every_time` / `allow_listed` / `gate_on_untrusted`, with capabilities ranked and shown on the approval card.",
        before="taxonomy unused",
        after="21,360 cases, 0 diverged",
        provenance="measured",
        repro="python3 -m pytest tests/ -k trust -q",
        evidence=("src/tool_capabilities.py",),
        rows=("P7-03", "P7-06", "D-2026-08-29-01", "D-2026-08-29-02"),
        how=(
            "The refactor was pinned by sweeping **every known tool x 20 hostile "
            "contents x taint x bypass x three lookup shapes** against an oracle "
            "transcribed from the previous commit — verdict *and* reason string, 0 "
            "diverged. Ranks are spaced by ten so a value can be inserted later without "
            "renumbering, which is the kind of decision that costs nothing now and a "
            "migration later."
        ),
    ),

    Claim(
        id="approval-honesty",
        area="Trust and approvals",
        headline="Four event types carried an approval flag no line of the frontend ever read.",
        stock="Every result card said `approved: true` whether or not anyone had approved it.",
        pantheon="The flag is read, and a card that was not approved does not say it was.",
        before="4 events lying",
        after="0",
        provenance="cited",
        repro="python3 -m pytest tests/ -k approval -q",
        evidence=("src/tool_execution.py",),
        rows=("P4-12", "P4-21"),
        how=(
            "The flag had been emitted on four events since exact approvals shipped, "
            "and nothing consumed it. **A permission UI that always says yes is worse "
            "than none**, because it trains the person to stop reading. The same row "
            "found `consume` returning a bare `None` four different ways — lapsed, "
            "unknown, somebody else's, and a decision the card does not offer — all "
            "four indistinguishable to the caller."
        ),
    ),

    # -- Licence and provenance ----------------------------------------------

    Claim(
        id="spdx",
        area="Licence and provenance",
        headline="Every file of program text now declares its licence, and no vendored file does. None did.",
        stock="No SPDX identifiers.",
        pantheon="Every shipped file of program text carries `AGPL-3.0-or-later`, and no vendored file does.",
        before="0 files",
        # `B411`. This said *1,541 files* — the count the day it was written —
        # while its own repro printed 1,653, and 2,187 on 2026-10-02. It grows
        # with every file added; the claim is the rule, the count is the
        # checker's.
        after="every file of program text",
        provenance="measured",
        repro="python3 .pantheon/check-spdx.py",
        evidence=(".pantheon/check-spdx.py",),
        rows=("P0-18", "B411"),
        how=(
            "The checker enforces **both directions**, and the second is the one that "
            "matters: a vendored third-party file must *not* claim this project's "
            "licence. A sweep that only adds headers relicenses other people's code by "
            "accident. **The file count is not written here**, because it is the "
            "checker's own first line and grows with every file added: this claim said "
            "*1,541* when it was written, and `check-spdx.py` counted 2,187 files of "
            "program text on 2026-10-02 (`B411`). What is claimed is what the checker "
            "fails on — a file of program text without the header, or a vendored file "
            "with it."
        ),
    ),

    Claim(
        id="credits",
        area="Licence and provenance",
        headline="Every shipped third-party file attributed, checked against the bytes on disk — 125 licence texts.",
        stock=(
            "Bundled third-party code without its licence text; the desktop builds "
            "redistributed a dozen libraries with attribution stripped."
        ),
        pantheon="Every shipped third-party file attributed, with the licence body at the version actually vendored.",
        # `B411`. This said `105 lines` -> `483 lines · 13 licence texts`:
        # `CREDITS.md`'s length before and after `P0-19` merged
        # `ACKNOWLEDGMENTS.md` into it (2026-08-27), and the thirteen texts
        # `P0-21b` added. Both were real and both were history — `CREDITS.md`
        # was 1,023 lines on 2026-10-02 — and neither is a number the repro
        # prints. The pair is now the defect and the checker's own count.
        before="12 bundled packages with no notice",
        after="125 licence texts, every shipped file attributed",
        provenance="counted",
        repro="python3 .pantheon/check-licences.py",
        evidence=("CREDITS.md", "licenses", ".pantheon/check-licences.py"),
        rows=("P0-19", "P0-20", "P0-21", "P0-21b", "P0-30", "D-2026-09-07-01", "B411", "B1959"),
        how=(
            "Each licence was **fetched from upstream at the version actually vendored "
            "here**, not reconstructed from memory; nine had their text fetched at two "
            "versions spanning the plausible range and compared byte for byte. The "
            "count itself was wrong twice — a `/*!`-only scan said five where a sweep "
            "across all comment forms found 23 copyright-bearing blocks in 955, and "
            "webpack had left **1,736 `node_modules/<package>/` paths inside a shipped "
            "blob**. AGPL compliance is not a paragraph; it is a file list. *Before* is "
            "`P0-21b`'s measurement of 2026-08-27 — twelve packages inside "
            "`html2pdf.bundle.min.js` with no notice anywhere in the repository — and it "
            "is a lower bound: `B420` later found React, `immutable` and nine more "
            "inside Swagger UI. "
            "*After* is `check-licences.py`'s own count of licence texts, and the "
            "checker fails on any shipped file nothing attributes. This claim used to "
            "read `105 -> 483 lines` and *thirteen licence texts*: `CREDITS.md`'s length "
            "before and after it absorbed `ACKNOWLEDGMENTS.md` (`P0-19`), and the "
            "texts `P0-21b` added — history, not a number its repro prints (`B411`)."
        ),
    ),

    # -- Dead code and wiring ------------------------------------------------

    Claim(
        id="wiring",
        area="Dead code and wiring",
        headline="Unreachable UI 78 -> 120 -> 23 -> 0 and ratcheted, with 1,524 lines deleted against 340 added.",
        stock="78 wiring defects: markup, handlers and ids that nothing could reach.",
        pantheon="A ratchet in CI that cannot go up.",
        before="78",
        # `B348`. This said **2** while `check-wiring.py` printed **120**, and the
        # repro carried `--max 124` against CI's ceiling — so a reader
        # following the ledger's own instruction ran a different gate from the
        # one guarding the tree, and the command disproved the claim it was
        # printed under. Both halves are now compared by `check-ledger.py`
        # against the checker and against `ci.yml`, so neither can drift again.
        #
        # `78 -> 120 -> 25` is not a regression: the `78` was counted before `B58`
        # widened the checker from four of the six places a lookup is written to
        # all six. The honest statement of the win is the ratchet, not the
        # count — the count went UP because the measurement got better, which is
        # the sort of thing a ledger has to be able to say about itself.
        #
        # `40 -> 25` on 2026-09-18: `P2-19` and `P2-20` wired the fifteen
        # `adm-*` ids that were the largest single group in the list — six
        # webhook, eight RAG and one feature-toggle target, all of them
        # markup that was never written for code that already existed. The
        # ceiling moved down with the count, which is the only direction it
        # is allowed to move.
        #
        # `25 -> 23` on 2026-10-22: `P24-12` drew `#tool-agents-btn` and
        # `#rail-agents`, two ids an inherited handler in `app.js` had looked up
        # for markup that was never written (an empty click listener, now gone).
        #
        # `23 -> 0` on 2026-10-25 (`B1444`–`B1446`): the deep audit confirmed all
        # 23 were dead lookups, none built at runtime. Twenty-one were deleted —
        # Rename AI (whose backend route never existed), the model-sort menu,
        # the composer's RAG-directory field, three admin launchers for the one
        # door Settings already is, and superseded duplicates. `/notes` now
        # calls the Notes window's own fullscreen instead of a button that was
        # never drawn.
        after="0",
        provenance="measured",
        repro="python3 .pantheon/check-wiring.py --max 0",
        evidence=(".pantheon/check-wiring.py",),
        rows=("P3-13", "P3-14", "P3-15"),
        how=(
            "The fix was **overwhelmingly deletion** — 1,524 lines removed against 340 "
            "added — which is what a wiring defect usually is: code that was written, "
            "shipped, and never reached. The companion route checker had a worse "
            "version of the same disease: it recursed, found nothing, and reported "
            "**23 routes when the real number was 443**, looking entirely correct while "
            "doing so. The figure above is the ceiling CI holds, and since 2026-10-25 "
            "the count as well: `check-wiring.py` reports **0** unresolved lookups and "
            "`ci.yml` refuses 1. It said `2` here until `B348`, against its own "
            "repro command printing `120` — the ledger failing on the ledger."
        ),
    ),

    Claim(
        id="specifiers",
        area="Dead code and wiring",
        headline="A 3,126-line module was parsed three times per page load.",
        stock="167 modules imported under 178 distinct specifiers — 11 forked.",
        pantheon="173 modules, 173 specifiers, 0 forked, enforced at `--max 0`.",
        before="11 forked",
        after="0",
        provenance="measured",
        repro="python3 .pantheon/check-specifiers.py --max 0",
        evidence=(".pantheon/check-specifiers.py",),
        rows=("P3-11", "B54", "B58"),
        how=(
            "The same file reached under `./x.js`, `/static/js/x.js` and `x.js` is "
            "three modules to a browser, with three copies of its module state. 42 "
            "specifier rewrites across 27 files, plus **eight service-worker precache "
            "entries that had never matched a request URL** — cached on every install "
            "and never once served.\n\n"
            "**The `0` was restated on 2026-09-14 and it had been true of a narrower "
            "question than the headline asked** (`B58`). The checker read static "
            "imports, dynamic imports and `<script src>` — four of the six places a "
            "URL is written here — and had no pattern for `<link rel=\"modulepreload\">` "
            "or for the service worker's own precache list. Widening it to both found "
            "**four more forked assets sitting in the blind spots**: `chat.js` "
            "preloaded at one version and executed at another, so 372 KB was fetched "
            "twice on every cold load; and `admin.js`, `emailInbox.js` and "
            "`sidebar-layout.js` precached bare while every importer used a version, "
            "which is three more entries that could never be served — the same defect "
            "as the eight above, recurring for the third time. 177 specifiers in "
            "scope, 0 forked. A ratchet is only as honest as the set it counts."
        ),
    ),

    Claim(
        id="silent-failures",
        area="Dead code and wiring",
        headline="440 silent exception handlers, 12 of them explained. The mutating ones are now zero.",
        stock="440 `except: pass` handlers across the tree; 12 carried any explanation.",
        pantheon="Every silent handler that mutates state is closed or explained, held at zero in CI.",
        before="26 mutating-and-silent",
        after="0",
        provenance="measured",
        repro="python3 .pantheon/check-silent-failures.py",
        evidence=(".pantheon/check-silent-failures.py",),
        rows=("P3-17",),
        how=(
            "Counted by AST, not grep — an earlier estimate said 199 and was wrong "
            "twice before the parser settled it at 440. The split is the useful part: "
            "**11 were genuinely hiding a failure** and now log, **15 were correct to "
            "swallow** and now say why. The remaining 402 are a ratchet that can only "
            "come down, because closing all of them at once would have been a very "
            "large change made on very little evidence."
        ),
    ),

    # -- Themes and contrast -------------------------------------------------

    Claim(
        id="contrast",
        area="Themes and contrast",
        headline="White-on-accent fails WCAG AA on 15 of 16 themes. The fix was not a new token.",
        stock="`color:#fff` hard-coded on the send button and 33 rules painting text on an undiluted accent.",
        pantheon="No global accent token, and every option the theme picker offers clears 4.5:1 on all sixteen themes by construction.",
        before="15 of 16 themes failing",
        after="0 by construction",
        provenance="measured",
        repro="python3 -m pytest tests/ -k contrast -q",
        evidence=("static/style.css",),
        rows=("P1-02", "P1-03", "D-2026-08-26-03", "D-2026-09-08-01"),
        how=(
            "**The obvious fix was measured and rejected.** Defining `--accent` "
            "globally would have flipped 553 sites carrying `var(--accent, var(--red))` "
            "to one colour and **collapsed all sixteen themes into one**. The count was "
            "re-measured four times across the phase — 508, 521, 535, then 816 sites at "
            "implementation — and each correction changed the answer. Two palettes "
            "(`cute`, `retrowave`) cannot reach 4.5:1 by any foreground choice, which "
            "is recorded as a known ceiling rather than quietly rounded away."
        ),
    ),
)
