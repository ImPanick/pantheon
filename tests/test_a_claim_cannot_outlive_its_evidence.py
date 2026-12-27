# SPDX-License-Identifier: AGPL-3.0-or-later
"""`P19` — the proof ledger, and the rules that keep it from becoming marketing.

The ledger's whole value is that a stranger can check it. That makes every way it
can quietly stop being true a defect, and these are the ways:

  * a claim outliving the file it cites
  * a claim citing a roadmap row nobody wrote
  * an `after` with no `before` — an assertion wearing a measurement's clothes
  * a fixture-measured number losing the word `fixture`
  * `LEDGER.md` hand-edited away from what the claims say
  * the README restating a figure that has since moved

**The tests here are about the checker, not about the prose.** `Law 20`: a test
that greps `LEDGER.md` for a nice sentence is testing the sentence. Each test
below breaks something and asserts the checker notices — because a checker that
passes on a broken tree is worse than no checker, and the only way to know is to
hand it a broken tree.
"""
from __future__ import annotations

import importlib.util
import os
import re
import shlex
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
CHECKER = ROOT / ".pantheon" / "check-ledger.py"
LEDGER = ROOT / "LEDGER.md"
README = ROOT / "README.md"


def _load():
    """Import the checker fresh, with `.pantheon` on the path for `ledger`."""
    if str(ROOT / ".pantheon") not in sys.path:
        sys.path.insert(0, str(ROOT / ".pantheon"))
    spec = importlib.util.spec_from_file_location("_check_ledger", CHECKER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def checker():
    """Module-scoped, because `B348`'s rule RUNS the checkers a claim's repro
    names — about twenty seconds between them — and `_checker_output` caches
    per process. Reloading the module per test threw that cache away and turned
    this file into a thirteen-minute run. Every test here patches through
    `monkeypatch`, which undoes itself, so one instance is enough; the two that
    need a pristine module call `_load()` directly."""
    return _load()


@pytest.fixture(scope="module")
def claims():
    if str(ROOT / ".pantheon") not in sys.path:
        sys.path.insert(0, str(ROOT / ".pantheon"))
    from ledger import claims as C

    return C


# --------------------------------------------------------------------------
# The tree as it stands
# --------------------------------------------------------------------------


def test_the_ledger_in_the_tree_is_what_the_claims_produce(checker):
    """Hand-editing LEDGER.md has to break something, or nothing stops it."""
    assert checker.verify() == []
    assert LEDGER.exists()
    assert LEDGER.read_text(encoding="utf-8") == checker.render()


def test_every_claim_carries_a_provenance_and_a_reproduction(claims):
    for claim in claims.CLAIMS:
        assert claim.provenance in claims.PROVENANCE, claim.id
        assert claim.repro.strip(), f"{claim.id} has no command a stranger can run"
        assert claim.how.strip(), f"{claim.id} does not say how we got there"


def test_every_cited_path_exists(claims):
    for claim in claims.CLAIMS:
        for path in claim.evidence:
            assert (ROOT / path).exists(), f"{claim.id} cites missing {path}"


def test_claim_ids_are_unique(claims):
    ids = [c.id for c in claims.CLAIMS]
    assert len(ids) == len(set(ids))


def test_no_area_renders_empty(claims):
    """An area header with nothing under it reads as a section somebody deleted."""
    used = {c.area for c in claims.CLAIMS}
    declared = {name for name, _ in claims.AREAS}
    assert used == declared, f"unused: {declared - used}, undeclared: {used - declared}"


# --------------------------------------------------------------------------
# The honesty rules, which are the reason this file exists
# --------------------------------------------------------------------------


def test_the_retrieval_numbers_are_labelled_fixture(claims):
    """The corpus says of itself that it tests the imagination. So must the ledger.

    These two rows carry the numbers a reader is most likely to quote and the
    ones least able to carry that weight. Losing the tag would not break a build
    or fail a test anywhere else in this repository — which is exactly why it is
    pinned here.
    """
    by_id = {c.id: c for c in claims.CLAIMS}
    for cid in ("retrieval-recall", "retrieval-mrr"):
        assert by_id[cid].provenance == "fixture"


def test_dropping_the_fixture_tag_is_caught(checker, claims, monkeypatch):
    swapped = tuple(
        c._replace(provenance="measured") if c.id == "retrieval-recall" else c
        for c in claims.CLAIMS
    )
    monkeypatch.setattr(claims, "CLAIMS", swapped)
    problems = checker.verify()
    assert any("retrieval-recall" in p and "fixture" in p for p in problems)


def test_a_claim_citing_a_missing_file_is_caught(checker, claims, monkeypatch):
    bad = claims.CLAIMS[0]._replace(id="probe", evidence=("no/such/file.py",))
    monkeypatch.setattr(claims, "CLAIMS", claims.CLAIMS + (bad,))
    assert any("no/such/file.py" in p for p in checker.verify())


def test_a_claim_citing_a_row_nobody_wrote_is_caught(checker, claims, monkeypatch):
    bad = claims.CLAIMS[0]._replace(id="probe", rows=("P99-99",))
    monkeypatch.setattr(claims, "CLAIMS", claims.CLAIMS + (bad,))
    assert any("P99-99" in p for p in checker.verify())


def test_an_after_with_no_before_is_caught(checker, claims, monkeypatch):
    """The shape this rule exists for: a number with nothing to compare it to."""
    bad = claims.CLAIMS[0]._replace(id="probe", before="", after="5")
    monkeypatch.setattr(claims, "CLAIMS", claims.CLAIMS + (bad,))
    assert any("probe" in p and "one-sided" in p for p in checker.verify())


def test_a_claim_with_no_reproduction_is_caught(checker, claims, monkeypatch):
    bad = claims.CLAIMS[0]._replace(id="probe", repro="   ")
    monkeypatch.setattr(claims, "CLAIMS", claims.CLAIMS + (bad,))
    assert any("probe" in p and "trust us" in p for p in checker.verify())


def test_an_unknown_provenance_tag_is_caught(checker, claims, monkeypatch):
    bad = claims.CLAIMS[0]._replace(id="probe", provenance="obviously")
    monkeypatch.setattr(claims, "CLAIMS", claims.CLAIMS + (bad,))
    assert any("probe" in p and "provenance" in p for p in checker.verify())


def test_losing_every_diffed_claim_is_caught(checker, claims, monkeypatch):
    """Without one, nothing in the ledger is measured against upstream's own tree."""
    flattened = tuple(
        c._replace(provenance="counted") if c.provenance == "diffed" else c
        for c in claims.CLAIMS
    )
    monkeypatch.setattr(claims, "CLAIMS", flattened)
    assert any("diffed" in p for p in checker.verify())


# --------------------------------------------------------------------------
# The README, which is the front door and had already rotted twice
# --------------------------------------------------------------------------


def test_the_readme_links_the_ledger():
    """A ledger nobody can find proves nothing — `Law 15`."""
    readme = README.read_text(encoding="utf-8")
    assert "LEDGER.md" in readme


def test_the_readme_test_badge_matches_the_ledger(checker, claims):
    by_id = {c.id: c for c in claims.CLAIMS}
    passing = by_id["tests"].after.split("·")[-1].strip().split()[0]
    readme = README.read_text(encoding="utf-8")
    assert f"tests-{passing.replace(',', '%2C')}%20passing" in readme
    assert f"**{passing} passing**" in readme


def test_the_checker_count_is_checked_against_ci(checker, claims, monkeypatch):
    """`B59`. The claim said **fifteen** while `ci.yml` listed seventeen.

    It had drifted twice with nobody noticing, because the number lived in
    prose and nothing compared it to the list — the same shape as the README
    figures this file already pins, and the same reason it matters: the
    ledger's own arithmetic is the first thing a sceptic checks.
    """
    assert checker._checker_count_problems() == []

    stated = int(re.match(r"(\d+)", {c.id: c for c in claims.CLAIMS}["checkers"].after).group(1))
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    live = len(re.findall(r"^\s*- name: check-[\w-]+\s*$", ci, re.M))
    assert stated == live, "the claim and CI disagree right now"


def test_a_checker_added_without_updating_the_claim_is_caught(checker, claims, monkeypatch):
    """The failure path, because a check that only ever passes proves nothing."""
    flattened = tuple(
        c._replace(after="1") if c.id == "checkers" else c
        for c in claims.CLAIMS
    )
    monkeypatch.setattr(claims, "CLAIMS", flattened)
    problems = checker._checker_count_problems()
    assert len(problems) == 1
    assert "`ci.yml` lists" in problems[0]


def test_readme_drift_is_caught(checker, claims, tmp_path, monkeypatch):
    """Move the badge, and the checker has to notice.

    The badge read `6,301 passing` against a suite of 8,642 before this rule
    existed. A stale number on the front page of a repository whose pitch is
    *our numbers are checkable* is the worst place to keep one.

    Derived, not typed — for the reason spelled out in the sibling below. This
    test was written with `tests-8%2C642%20passing` hard-coded and went stale
    the next time the suite grew: the `.replace` matched nothing, the README
    stayed valid, the checker reported no problem, and the assertion failed for
    the opposite of the reason it was written. Twice now, in two adjacent tests.
    """
    by_id = {c.id: c for c in claims.CLAIMS}
    passing = by_id["tests"].after.split("\u00b7")[-1].strip().split()[0]
    badge = f"tests-{passing.replace(',', '%2C')}%20passing"
    readme = README.read_text(encoding="utf-8")
    assert badge in readme, "the README badge is already out of step with the ledger"
    fake = tmp_path / "README.md"
    fake.write_text(readme.replace(badge, "tests-9%2C999%20passing"), encoding="utf-8")
    monkeypatch.setattr(checker, "README", fake)
    assert any("badge" in p for p in checker.verify())


def test_the_readme_trend_is_the_ship_lines_own(checker):
    """`B1148`. The README's trend sentence and checker count, held to the
    functions that compute them. Fails on the README as it stood on 2026-10-02:
    *49.7% → 63.0%*, *192 → 229*, *237 … 200*, *1.185* and *Twenty-three*."""
    assert checker._readme_trend_problems() == []


def test_a_copied_trend_and_a_stale_checker_count_are_caught(checker, tmp_path, monkeypatch):
    """Three mutations, each asserted to have *applied* before its problem is
    expected.

    **This test rotted on 2026-10-17 and the sibling above had already written
    down how.** The checker-count mutation was typed — `"Twenty-four checkers
    run in CI"` → `"Twenty-three …"` — and the day `check-contrast.py` became
    the twenty-fifth, the `.replace` matched nothing, the README stayed valid,
    the checker reported no problem about it, and the final assertion failed for
    the opposite of the reason it was written. That is the third time in three
    adjacent tests, which is enough to say the shape is the defect: a mutation
    test that does not check its own mutation landed is a test that reports the
    tree broken when it is the test that is stale.

    So the count is derived from `ci.yml` the way `_readme_trend_problems()`
    derives it, and each `.replace` is asserted to have changed the text. A
    stale literal now fails as *"this mutation no longer applies"* rather than
    as *"the checker missed something"*.
    """
    # Whitespace flattened, as the checker reads it: the README wraps its prose.
    readme = " ".join(README.read_text(encoding="utf-8").split())
    t = checker._ship_line().trend_summary(checker.TRACKER.read_text(encoding="utf-8"))
    live = len(re.findall(r"^\s*- name: check-[\w-]+\s*$",
                          (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"),
                          re.M))
    assert live >= 2, "ci.yml lists no checkers — nothing to go stale about"

    mutations = [
        (f"**{t['done_from']}% → {t['done_to']}%**", "**49.7% → 63.0%**"),
        (f"{checker._count_word(live, capital=True)} checkers run in CI",
         f"{checker._count_word(live - 1, capital=True)} checkers run in CI"),
    ]
    # `B1756`: a window with nothing closed has no ratio, and the README says so
    # in words; the checker then holds no ratio to it.
    if t["ratio"]:
        mutations.append((f"ratio of **{t['ratio']}**", "ratio of **1.185**"))
    stale = readme
    for current, wrong in mutations:
        assert current in stale, (
            f"the README no longer says {current!r}, so this mutation cannot "
            "apply — the literal is stale, not the checker")
        stale = stale.replace(current, wrong)
    assert stale != readme

    fake = tmp_path / "README.md"
    fake.write_text(stale, encoding="utf-8")
    monkeypatch.setattr(checker, "README", fake)
    problems = checker._readme_trend_problems()
    assert any("% →" in p for p in problems), problems
    assert (not t["ratio"]) or any("ratio of" in p for p in problems), problems
    assert any("checkers run in CI" in p for p in problems), problems
    assert any(p in checker.verify() for p in problems)


@pytest.mark.parametrize("n,word", [(0, "none"), (3, "three"), (20, "twenty"),
                                    (24, "twenty-four"), (31, "thirty-one")])
def test_the_readme_spells_its_counts(checker, n, word):
    assert checker._count_word(n) == word
    assert checker._count_word(n, capital=True) == word[:1].upper() + word[1:]


def test_tracker_total_drift_is_caught(checker, tmp_path, monkeypatch):
    """Derive the current figures rather than typing them.

    Written first with `376 tracked tasks, 170 done` hard-coded, which stopped
    being true six rows later in the same sitting: the `.replace` silently
    matched nothing, the README stayed correct, the checker reported no problem
    and **the test failed for the opposite of the reason it was written**. A
    pinned figure inside the test that pins figures. The suite found it.
    """
    total = next(
        line for line in
        (ROOT / ".pantheon" / "ROADMAP.md").read_text(encoding="utf-8").splitlines()
        if line.startswith("| **Total**")
    )
    cells = [c.strip().strip("*") for c in total.split("|")]
    current = f"**{cells[3]} tracked tasks, {cells[6]} done"
    readme = README.read_text(encoding="utf-8")
    assert current in readme, "the README is already out of step with the tracker"
    fake = tmp_path / "README.md"
    fake.write_text(readme.replace(current, "**1 tracked tasks, 1 done"), encoding="utf-8")
    monkeypatch.setattr(checker, "README", fake)
    assert any("tracked tasks" in p for p in checker.verify())


# --------------------------------------------------------------------------
# The footgun the naming created
# --------------------------------------------------------------------------


def test_running_the_checker_bare_writes_nothing():
    """`release-gate.py` runs undeclared `.pantheon/check-*.py` with NO arguments.

    A script in that directory that regenerates a tracked file when called bare
    would rewrite the tree mid-gate, and the gate would pass because it did.
    Verifying is the default; writing takes `--write`.
    """
    before = LEDGER.read_text(encoding="utf-8")
    mtime = LEDGER.stat().st_mtime
    proc = subprocess.run(
        [sys.executable, str(CHECKER)], cwd=str(ROOT), capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert LEDGER.read_text(encoding="utf-8") == before
    assert LEDGER.stat().st_mtime == mtime


def test_a_stale_ledger_fails_the_default_invocation(tmp_path, monkeypatch):
    """The staleness rule is the one that stops a hand-edit surviving."""
    module = _load()
    fake = tmp_path / "LEDGER.md"
    fake.write_text("# not what the claims say\n", encoding="utf-8")
    monkeypatch.setattr(module, "OUTPUT", fake)
    monkeypatch.setattr(sys, "argv", ["check-ledger.py"])
    assert module.main() == 1


# --------------------------------------------------------------------------
# What the rendered file must contain, because leaving it out is the failure mode
# --------------------------------------------------------------------------


def test_the_ledger_states_what_it_does_not_prove(checker):
    """A ledger with no limitations section reads as marketing, and is treated so."""
    rendered = checker.render()
    assert "## What this ledger does not prove" in rendered
    assert "unmerged" in rendered or "behind" in rendered


def _limitations(rendered: str) -> str:
    return rendered.split("## What this ledger does not prove", 1)[1].split("\n## ", 1)[0]


def _reproducing(rendered: str) -> str:
    return rendered.split("## Reproducing all of it", 1)[1].split("\n## ", 1)[0]


def test_the_limitations_state_what_the_claims_say(checker, claims):
    """`B1147`. The limitations restated three figures as literals — *8,819
    passing*, *all 15 checkers*, *Seven upstream commits* — while the claims
    above them said 14,154, 24 and 8. That section is not a claim, so `B348`'s
    rule never looked at it. Each figure is now the owning claim's."""
    by_id = {c.id: c for c in claims.CLAIMS}
    rendered = checker.render()
    passing = by_id["tests"].after.split("·")[-1].strip().split()[0]
    checkers = re.match(r"(\d+)", by_id["checkers"].after).group(1)
    behind = int(re.match(r"(\d+)", by_id["behind-upstream"].after).group(1))
    assert f"{passing} passing" in _limitations(rendered)
    assert f"all {checkers} checkers" in _reproducing(rendered)
    said = checker._WORDS[behind] if behind < len(checker._WORDS) else str(behind)
    assert f"**{said} upstream commits" in _limitations(rendered)
    for stale in ("8,819", "all 15 checkers", "Seven upstream commits are unmerged"):
        assert stale not in rendered, stale


def test_moving_a_claim_moves_the_limitations(checker, claims, monkeypatch):
    """The direction that matters: a claim changes and the sentence follows,
    with no second edit anybody has to remember (`Law 7`)."""
    moved = tuple(
        c._replace(after="1200 test files · 15,001") if c.id == "tests"
        else c._replace(after="31") if c.id == "checkers"
        else c._replace(after="3 with no patch-equivalent here (3 docs/deps)")
        if c.id == "behind-upstream" else c
        for c in claims.CLAIMS
    )
    monkeypatch.setattr(claims, "CLAIMS", moved)
    rendered = checker.render()
    assert "15,001 passing" in _limitations(rendered)
    assert "all 31 checkers" in _reproducing(rendered)
    assert "**Three upstream commits have no patch-equivalent here** (3 docs/deps)." \
        in _limitations(rendered)
    assert "14,154" not in _limitations(rendered)


def test_a_limitation_claim_that_changes_shape_fails_the_render(checker, claims,
                                                                monkeypatch):
    """A claim whose `after` no longer reads as the limitation expects stops
    the render, rather than rendering the sentence around a wrong number."""
    broken = tuple(c._replace(after="about eight") if c.id == "behind-upstream" else c
                   for c in claims.CLAIMS)
    monkeypatch.setattr(claims, "CLAIMS", broken)
    with pytest.raises(ValueError, match="behind-upstream"):
        checker.render()


def test_the_ledger_names_every_deleted_file(claims):
    """*We add, never subtract* is a claim with counter-examples, so name them.

    537 added against 7 removed is only evidence if the seven are named. A row
    that states the ratio and not the exceptions has not earned the first
    number. The fifth arrived on 2026-09-12 and the claim's headline, its
    figure and its prose all had to move together — the headline said five
    while the sentence under it still said four, which no checker catches
    because both are prose. The sixth and seventh arrived on 2026-10-02
    (`B71`, `P0-13`: upstream's two pictures under Pantheon's filenames). The
    last nine arrived on 2026-10-27 (`B1167`: upstream's eight recordings of
    its own interface, and their encoder).
    """
    by_id = {c.id: c for c in claims.CLAIMS}
    claim = by_id["add-never-subtract"]
    text = claim.pantheon
    assert "minus sixteen files" in text, "the prose must agree with the headline"
    assert "Sixteen removed" in claim.headline and "16 removed" in claim.after
    for deleted in (
        "ACKNOWLEDGMENTS.md",
        "odysseus.zsh",
        "GohuFont.ttf",
        "reminders.js",
        "pantheon-wordmark.png",
        "pantheon.jpg",
        "pantheon-browser.jpg",
        "docs/*.webm",
        "encode_previews.sh",
    ):
        assert deleted in text, f"{deleted} is deleted in the tree and unnamed in the ledger"


def test_the_ledger_prints_how_to_read_a_provenance_tag(checker, claims):
    rendered = checker.render()
    for tag in claims.PROVENANCE:
        assert f"**`{tag}`**" in rendered, f"{tag} is used but never explained"


# --------------------------------------------------------------------------
# Three rules a mutation run found untested — each one asserted against the
# DATA above and never against the CHECKER, so switching the rule off changed
# nothing and every test still passed. That is the same defect as a scan
# satisfied by a name inside `if False:`: the assertion was real and it was
# pointed at the wrong object.
# --------------------------------------------------------------------------


def test_a_claim_with_no_method_is_caught(checker, claims, monkeypatch):
    """`how` is the part worth reading. A row without it is a bullet point."""
    bad = claims.CLAIMS[0]._replace(id="probe", how="  ")
    monkeypatch.setattr(claims, "CLAIMS", claims.CLAIMS + (bad,))
    assert any("probe" in p and "how" in p for p in checker.verify())


def test_two_claims_sharing_an_id_is_caught(checker, claims, monkeypatch):
    """Ids address rows from elsewhere; two rows answering to one is a silent swap."""
    twin = claims.CLAIMS[0]._replace(headline="a different headline entirely")
    monkeypatch.setattr(claims, "CLAIMS", claims.CLAIMS + (twin,))
    problems = checker.verify()
    assert any(claims.CLAIMS[0].id in p and "share this id" in p for p in problems)


def test_a_claim_in_an_undeclared_area_is_caught(checker, claims, monkeypatch):
    """An area not in AREAS renders nowhere — the claim vanishes from the output."""
    bad = claims.CLAIMS[0]._replace(id="probe", area="Somewhere Else")
    monkeypatch.setattr(claims, "CLAIMS", claims.CLAIMS + (bad,))
    assert any("probe" in p and "AREAS" in p for p in checker.verify())


def test_an_undeclared_area_renders_a_summary_row_with_no_section(checker, claims, monkeypatch):
    """Why the rule above matters, and it is worse than "the claim disappears".

    Written expecting the claim to vanish entirely. It does not: the at-a-glance
    table iterates `CLAIMS` while the body iterates `AREAS`, so a claim in an
    undeclared area **appears in the summary table and has no section below it**
    — a headline promising detail that is not there, which is a worse failure
    than an absence because a reader cannot tell it happened.
    """
    bad = claims.CLAIMS[0]._replace(
        id="probe", area="Somewhere Else", headline="a headline with no section",
    )
    monkeypatch.setattr(claims, "CLAIMS", claims.CLAIMS + (bad,))
    rendered = checker.render()
    assert "| a headline with no section |" in rendered, "expected it in the summary table"
    assert "### a headline with no section" not in rendered, "expected no detail section"


# --------------------------------------------------------------------------
# The one rule that depends on something not every checkout has
# --------------------------------------------------------------------------


def test_the_upstream_gap_is_checked_live_where_the_remote_exists(checker, claims, monkeypatch):
    """`P19-05` asked for the behind-by-N to be measured, not typed.

    It cannot always be — the `upstream` remote lives on the deployment box and
    the mirror's history starts at an import commit. So the rule runs where it
    can and is silent where it cannot, and both halves need proving: a rule that
    only ever takes the silent branch is not a rule.
    """

    class _Result:
        def __init__(self, code, out):
            self.returncode, self.stdout = code, out

    # `git cherry` output: `+` is a commit we have no patch-equivalent for,
    # `-` is one we do. Counting lines rather than reading a number is the
    # whole correction — see the checker's own comment for why `rev-list` was
    # wrong, which this ledger's check is what discovered.
    def _cherry(plus, minus=0):
        return _Result(0, "\n".join(["+ " + "a" * 40] * plus + ["- " + "b" * 40] * minus))

    monkeypatch.setattr(checker.subprocess, "run", lambda *a, **k: _cherry(40))
    problems = checker._upstream_gap_problems()
    assert any("upstream moved" in p for p in problems), "drift not caught"

    stated = int({c.id: c for c in claims.CLAIMS}["behind-upstream"].after.split()[0])
    monkeypatch.setattr(checker.subprocess, "run", lambda *a, **k: _cherry(stated, minus=5))
    assert checker._upstream_gap_problems() == [], "agreement reported as a problem"


def test_a_cherry_picked_fix_stops_counting_as_behind(checker, claims, monkeypatch):
    """The bug this check had, caught by the check itself.

    `git rev-list FORK..upstream` does not fall when a fix is cherry-picked,
    because a cherry-pick is a new commit with a new sha — so after landing
    five upstream fixes the count still said twelve and the ledger would have
    been forced to keep claiming a gap it had just closed. `git cherry`
    compares patch ids, so an equivalent patch registers as `-`.
    """

    class _Result:
        def __init__(self, code, out):
            self.returncode, self.stdout = code, out

    # N absent, five equivalent: only the N may count. **N is read from the
    # claim, not typed here.** Written first with a literal seven, which went
    # stale the next time upstream moved and failed on a checker that was
    # working — the third time this file has been bitten by a pinned figure
    # inside a test whose job is to check figures.
    import re

    stated = int(re.match(r"(\d+)", {c.id: c for c in claims.CLAIMS}["behind-upstream"].after).group(1))
    out = "\n".join(["+ " + "a" * 40] * stated + ["- " + "b" * 40] * 5)
    monkeypatch.setattr(checker.subprocess, "run", lambda *a, **k: _Result(0, out))
    assert checker._upstream_gap_problems() == []

    # And one more absent commit than the claim admits to is the failure this
    # check exists for.
    out = "\n".join(["+ " + "a" * 40] * (stated + 1) + ["- " + "b" * 40] * 5)
    monkeypatch.setattr(checker.subprocess, "run", lambda *a, **k: _Result(0, out))
    problems = checker._upstream_gap_problems()
    assert len(problems) == 1 and "upstream moved" in problems[0]
    assert "git cherry" in problems[0], (
        "the message named `git rev-list`, which is the command this check was "
        "corrected away from — it would send a reader to reproduce the wrong number"
    )


def test_a_checkout_without_the_upstream_remote_is_not_a_failure(checker, monkeypatch):
    """Most checkouts have no `upstream` remote. That is normal, not broken."""

    class _Result:
        returncode, stdout = 128, ""

    monkeypatch.setattr(checker.subprocess, "run", lambda *a, **k: _Result())
    assert checker._upstream_gap_problems() == []


def test_losing_the_upstream_gap_claim_is_caught(checker, claims, monkeypatch):
    """Deleting the row that admits the weakness must not be a silent pass."""
    without = tuple(c for c in claims.CLAIMS if c.id != "behind-upstream")
    monkeypatch.setattr(claims, "CLAIMS", without)
    assert any("no longer states the gap" in p for p in checker._upstream_gap_problems())


def test_the_gap_is_measured_with_git_cherry_not_rev_list(checker, monkeypatch):
    """The command IS the correction, so the command is what gets asserted.

    Every other test here mocks `subprocess.run` wholesale and never looks at
    the argv — so swapping `git cherry` back to `git rev-list` survived them
    all, which is the one mutation that undoes this fix entirely.
    """
    seen = {}

    class _Result:
        returncode = 0
        stdout = ""

    def _capture(argv, *a, **k):
        seen["argv"] = list(argv)
        return _Result()

    monkeypatch.setattr(checker.subprocess, "run", _capture)
    checker._upstream_gap_problems()
    assert seen["argv"][:2] == ["git", "cherry"], (
        f"the gap is measured with {seen['argv'][:2]}; `rev-list` cannot see a "
        f"cherry-picked fix and would report a gap that is already closed"
    )
    assert "rev-list" not in seen["argv"]


# --------------------------------------------------------------------------
# `B348` — the claim, against the command the claim tells you to run
# --------------------------------------------------------------------------
#
# The ledger's whole thesis is that every claim carries a command a stranger can
# run. For `wiring` the command **disproved the claim**: `after 2` against
# `check-wiring.py` printing `UNRESOLVED 120`, with a repro of `--max 124`
# against CI's `--max 120` — so the reader ran a different gate from the one
# guarding the tree. `check-ledger.py` had a rule for the checker COUNT and two
# for the README, and none comparing a claim to the checker its own repro names.


def test_the_wiring_claim_now_matches_the_checker_and_the_ci_ceiling(checker, claims):
    """The specific correction, stated as the thing it has to keep being."""
    wiring = next(c for c in claims.CLAIMS if c.id == "wiring")
    output = checker._checker_output(".pantheon/check-wiring.py")
    name, live = checker._repro_headline(output)
    assert name == "UNRESOLVED"
    assert wiring.after.strip() == str(live), (
        f"the wiring claim says {wiring.after!r} and check-wiring.py says {live}")
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    ceiling = re.search(r"check-wiring\.py\s+--max\s+(\d+)", ci).group(1)
    assert f"--max {ceiling}" in wiring.repro


def test_a_claim_whose_repro_prints_a_different_number_is_caught(checker, claims,
                                                                 monkeypatch):
    """The general rule, not the one correction. This is `B348` re-armed."""
    wiring = next(c for c in claims.CLAIMS if c.id == "wiring")
    bad = wiring._replace(id="probe", after="2")
    monkeypatch.setattr(claims, "CLAIMS", claims.CLAIMS + (bad,))
    problems = checker.verify()
    assert any("probe" in p and "disproves the claim" in p for p in problems), problems


def test_a_repro_ceiling_that_is_not_the_ci_ceiling_is_caught(checker, claims,
                                                              monkeypatch):
    """A reader following the ledger must run the gate that guards the tree."""
    wiring = next(c for c in claims.CLAIMS if c.id == "wiring")
    bad = wiring._replace(
        id="probe", repro="python3 .pantheon/check-wiring.py --max 124")
    monkeypatch.setattr(claims, "CLAIMS", claims.CLAIMS + (bad,))
    problems = checker.verify()
    assert any("probe" in p and "different gate" in p for p in problems), problems


def test_a_repro_naming_a_checker_that_is_gone_is_caught(checker, claims,
                                                         monkeypatch):
    bad = claims.CLAIMS[0]._replace(
        id="probe", repro="python3 .pantheon/check-nothing-here.py")
    monkeypatch.setattr(claims, "CLAIMS", claims.CLAIMS + (bad,))
    assert any("probe" in p and "does not exist" in p for p in checker.verify())


def test_a_checker_that_measured_nothing_does_not_disprove_anything(checker):
    """`Law 20` turned on this rule itself.

    A checker that enumerated no files prints every count as zero — a checkout
    with no `.git`, for one — and reading that as *the claim is wrong* is the
    tautology this file exists to refuse. It becomes a NOTE instead.
    """
    assert checker._measured_anything("lookups 3  ·  UNRESOLVED 0")
    assert not checker._measured_anything("lookups 0  ·  UNRESOLVED 0")


def test_the_repro_rule_reports_rather_than_fails_a_different_metric(checker, claims,
                                                                     monkeypatch):
    """A claim stating a number its checker never prints is a NOTE, not a
    failure, because deciding what a number means needs the person who measured
    it. `B411` was four of them; this is the rule, kept armed with the
    `tracker` claim exactly as it read until 2026-10-02."""
    tracker = next(c for c in claims.CLAIMS if c.id == "tracker")
    probe = tracker._replace(id="probe",
                             after="370 rows, every one recounted against its section")
    monkeypatch.setattr(claims, "CLAIMS", claims.CLAIMS + (probe,))
    problems, notes = checker._repro_problems()
    assert not any(p.startswith("probe:") for p in problems), problems
    assert any(n.startswith("probe:") and "prints no such number" in n
               for n in notes), notes


def test_no_claim_states_a_number_its_own_repro_never_prints(checker):
    """`B411`'s `Verify:` — *"`check-ledger.py` prints no NOTEs"*. Fails on the
    tree as it stood: `tracker` 370 against 416, `spdx` 1,541 against 2,187,
    `credits` 483 lines and 13 texts against 55, and `fan-out`'s 40 against a
    checker that counts call sites."""
    problems, notes = checker._repro_problems()
    assert problems == [], problems
    assert notes == [], notes


def test_the_restated_claims_claim_what_their_checker_fails_on(checker, claims):
    """`tracker` and `spdx` no longer restate a count that moves every wave; they
    state the rule their checker enforces. So the checker has to be enforcing
    it, here and now — driven, not read."""
    by_id = {c.id: c for c in claims.CLAIMS}
    for cid, script, verdict in (("tracker", ".pantheon/check-tracker.py", "tracker OK"),
                                 ("spdx", ".pantheon/check-spdx.py", "spdx OK")):
        assert not re.match(r"\d", by_id[cid].after.strip()), by_id[cid].after
        assert script in by_id[cid].repro
        output = checker._checker_output(script)
        assert output.startswith(verdict), output[:300]


def test_the_fan_out_claim_is_the_budget_its_repro_prints(checker, claims):
    """The 40 is `HF_MAX_REQUESTS_PER_REFRESH`, and the repro prints it from the
    module that spends it. Run, not read: the one-liner the ledger prints is
    the one executed here."""
    fan_out = next(c for c in claims.CLAIMS if c.id == "fan-out")
    code = checker._repro_inline(fan_out.repro)
    assert code, fan_out.repro
    name, value = checker._repro_headline(checker._inline_output(code))
    from services.hwfit import hf_discovery
    assert (name, value) == ("BUDGET", hf_discovery.HF_MAX_REQUESTS_PER_REFRESH)
    assert fan_out.after.split(",")[0] == str(value)
    # And the repro still runs the tests that hold a refresh to that budget.
    assert "tests/test_hf_discovery_politeness.py" in fan_out.repro


def test_a_one_liner_repro_that_disproves_its_claim_is_caught(checker, claims,
                                                              monkeypatch):
    fan_out = next(c for c in claims.CLAIMS if c.id == "fan-out")
    probe = fan_out._replace(id="probe", after="50, budgeted and shared")
    monkeypatch.setattr(claims, "CLAIMS", claims.CLAIMS + (probe,))
    problems = checker.verify()
    assert any(p.startswith("probe:") and "disproves the claim" in p
               for p in problems), problems


def test_the_first_command_of_a_repro_is_the_one_judged(checker, claims, monkeypatch):
    """A repro that prints the claim's number first and names a checker after
    it is judged by the number it prints — the checker is a further step for
    the reader, not the claim's evidence. Exactly `fan-out`'s old trap the
    other way round: the 40 would be looked for in a call-site count again."""
    fan_out = next(c for c in claims.CLAIMS if c.id == "fan-out")
    code = checker._repro_inline(fan_out.repro)
    probe = fan_out._replace(
        id="probe",
        repro=f"python3 -c {shlex.quote(code)} && python3 .pantheon/check-outbound.py --max 109")
    monkeypatch.setattr(claims, "CLAIMS", claims.CLAIMS + (probe,))
    problems, notes = checker._repro_problems()
    assert not [x for x in problems + notes if x.startswith("probe:")], (problems, notes)


def test_a_one_liner_repro_that_does_not_run_is_caught(checker, claims, monkeypatch):
    """A one-liner that exits non-zero measured nothing, so it is a problem —
    not a NOTE about a number it never got the chance to print."""
    fan_out = next(c for c in claims.CLAIMS if c.id == "fan-out")
    probe = fan_out._replace(
        id="probe", repro='python3 -c "import a_module_this_repo_does_not_have"')
    monkeypatch.setattr(claims, "CLAIMS", claims.CLAIMS + (probe,))
    problems = checker.verify()
    assert any(p.startswith("probe:") and "could not be run" in p
               for p in problems), problems


# --------------------------------------------------------------------------
# `B349` — two dates, two meanings
# --------------------------------------------------------------------------


def test_the_clone_date_and_the_commit_date_are_stated_separately(claims):
    """`2026-08-20` is when `b4d1293` was committed upstream; `2026-08-24` is
    the day the fork began, in UTC — the date of this repository's first commit
    of its own, `a4c44567`. The repository stated both for one event, sixty
    lines apart in the README, so they are labelled, not merged. (Until
    2026-10-02 this said neither was confirmable from a worktree; the fork
    point was confirmed by `B860` and the first commit by the integrator's
    reading on the owner's machine — see `claims.py`.)"""
    assert claims.FORK_POINT_DATE != claims.FORK_CLONE_DATE
    assert claims.FORK_CLONE_DATE == "2026-08-24"
    assert claims.FORK_POINT_DATE == "2026-08-20"
    assert claims.FORK_FIRST_COMMIT == "a4c44567"


def test_the_clone_date_matches_the_agpl_notice(checker):
    """`NOTICE` is the §5(a) attribution surface, and it carries both dates on
    labelled lines: *Fork point: committed upstream* and *Date of fork*."""
    assert checker._fork_date_problems() == []
    notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
    assert re.search(r"Date of fork\s*:\s*2026-08-24", notice)
    assert re.search(r"Fork point\s*:\s*committed upstream\s+2026-08-20", notice)


def test_a_notice_that_drifts_from_the_clone_date_is_caught(checker, claims,
                                                            monkeypatch):
    monkeypatch.setattr(claims, "FORK_CLONE_DATE", "2026-01-01")
    problems = checker._fork_date_problems()
    assert any("FORK_CLONE_DATE" in p for p in problems), problems


def test_a_notice_that_drifts_from_the_fork_point_date_is_caught(checker, claims,
                                                                 monkeypatch):
    """`B349`'s own `Verify:` — *"a checker compares `claims.py`'s
    `FORK_POINT_DATE` with `NOTICE`"*. Until 2026-10-02 `NOTICE` did not state
    the fork point's date at all, so there was nothing to compare."""
    monkeypatch.setattr(claims, "FORK_POINT_DATE", "2026-08-21")
    problems = checker._fork_date_problems()
    assert any("NOTICE says the fork point was committed upstream on 2026-08-20"
               in p and "FORK_POINT_DATE is 2026-08-21" in p for p in problems), problems


def _surfaces(checker, **replacing):
    """The real surfaces, with some replaced — so a probe is judged alongside
    everything the tree already says."""
    surfaces = checker._fork_surfaces()
    surfaces.update(replacing)
    return surfaces


def test_every_surface_a_reader_is_told_a_fork_date_on_labels_it(checker):
    """Both dates, on all five surfaces, each under its own label. Asserted as
    what the scan FOUND, so a scan that matched nothing cannot pass."""
    mentions, problems = checker._fork_date_mentions(checker._fork_surfaces())
    assert problems == []
    found = {(surface, meaning) for surface, _date, meaning in mentions}
    for surface in ("NOTICE", "README.md", "CREDITS.md", "CHANGELOG.md"):
        assert (surface, "point") in found, (surface, sorted(found))
        assert (surface, "began") in found, (surface, sorted(found))
    assert ("LEDGER.md", "point") in found, sorted(found)


@pytest.mark.parametrize("surface, sentence", [
    # The README's *Licence* line as it stood until 2026-10-02.
    ("README.md", "Pantheon is a modified version of Odysseus, forked from "
                  "commit `b4d1293` on 24 August 2026 and released under the same licence."),
    # `CREDITS.md`'s *Forked at*, as it stood.
    ("CREDITS.md", "- **Forked at:** `b4d1293`, 2026-08-24"),
    # The ledger's own header, as it stood.
    ("LEDGER.md", "> Fork point `b4d1293`, 2026-08-20 — *fix(agent): drop it*."),
])
def test_an_unlabelled_fork_date_is_caught(checker, surface, sentence):
    """The shape of the defect: a date beside the fork commit with nothing to
    say which of the two events it is."""
    problems = checker._fork_date_problems(_surfaces(checker, **{surface: sentence}))
    assert any(p.startswith(f"{surface}:") and "has no label" in p
               for p in problems), problems


def test_a_fork_date_under_the_other_label_is_caught(checker):
    """The label nearest the date decides — so the upstream commit's date
    presented as the day the fork began is refused, even with *committed*
    earlier in the same clause."""
    sentence = ("Forked from `b4d1293`, committed upstream, and the fork "
                "began on 20 August 2026.")
    problems = checker._fork_date_problems(_surfaces(checker, **{"README.md": sentence}))
    assert any("README.md: 2026-08-20" in p and "says 'began'" in p
               for p in problems), problems


def test_a_third_fork_date_is_caught(checker):
    sentence = "Forked from `b4d1293` on 2026-08-25, which is neither date."
    problems = checker._fork_date_problems(_surfaces(checker, **{"CHANGELOG.md": sentence}))
    assert any("CHANGELOG.md: a fork date of 2026-08-25" in p for p in problems), problems


def test_a_date_that_is_not_about_the_fork_is_left_alone(checker):
    """`Law 10` the other way: the README's own status line says *"this fork
    inherited and carried were cleared on 2026-09-12"*, and the word *fork* in
    a sentence is not a fork date. Nor is a date in the sentence AFTER one that
    says *forked from*: the clause ends at the full stop."""
    sentence = ("Pantheon was forked from `b4d1293`, which was committed upstream "
                "on 2026-08-20. The fourteen standing failures this fork inherited "
                "and carried were cleared on 2026-09-12. Measured against the fork "
                "point `b4d1293` on 2026-10-02.")
    problems = checker._fork_date_problems(_surfaces(checker, **{"README.md": sentence}))
    assert problems == [], problems


def test_collapsing_the_two_dates_into_one_is_caught(checker, claims, monkeypatch):
    """If they ever really coincide, that has to be said where they are defined
    rather than arrived at by somebody deleting one of them."""
    monkeypatch.setattr(claims, "FORK_CLONE_DATE", claims.FORK_POINT_DATE)
    problems = checker._fork_date_problems()
    assert any("two different events" in p for p in problems), problems


def test_the_fork_point_confirms_its_own_date_where_the_history_reaches_it(claims):
    """`B860`. This used to assert `b4d1293` is **un**reachable, and it said so
    with instructions: *"if this ever starts passing, `git show` the commit and
    give the owner a date instead of a choice."*

    It started passing. The container's clone begins at `fff72ec baseline:
    cybertooth c3b2120`, a snapshot import with no upstream history in it, and
    that is the only machine this test had ever run on. CI checks out with
    `fetch-depth: 0` — 2,285 commits, the fork point among them — and on the
    first run that ever completed, this test went red **for finding the
    evidence it was written to wait for**.

    So it does what its own instructions said. Where the history reaches the
    commit, the claimed date is checked against the commit; where it does not,
    the label stands and the other four tests in this section hold it honest.
    A test that asserts the absence of evidence can only pass where the
    evidence is absent, and that is not a property of this repository — it is a
    property of one clone.
    """
    proc = subprocess.run(["git", "cat-file", "-t", claims.FORK_POINT],
                          cwd=str(ROOT), capture_output=True, text=True)
    if proc.returncode != 0:
        # Shallow clone, or a snapshot import: nothing to confirm against, and
        # `FORK_POINT_DATE` remains what it has always been — a reading taken
        # elsewhere and labelled as such.
        assert claims.FORK_POINT_DATE and claims.MEASURED_ON
        return

    shown = subprocess.run(
        ["git", "show", "-s", "--format=%aI%n%cI%n%s", claims.FORK_POINT],
        cwd=str(ROOT), capture_output=True, text=True, check=True)
    authored, committed, subject = shown.stdout.strip().split("\n", 2)
    assert subject.strip() == claims.FORK_POINT_SUBJECT, (
        f"{claims.FORK_POINT} is reachable and is a different commit than the "
        f"one the ledger names:\n  ledger: {claims.FORK_POINT_SUBJECT}\n"
        f"  commit: {subject.strip()}")
    assert authored[:10] == claims.FORK_POINT_DATE, (
        f"FORK_POINT_DATE says {claims.FORK_POINT_DATE}; the commit was "
        f"authored {authored}")
    assert committed[:10] == claims.FORK_POINT_DATE, (
        f"FORK_POINT_DATE says {claims.FORK_POINT_DATE}; the commit was "
        f"committed {committed}")
    # And the other date is still a different fact about a different event.
    assert claims.FORK_CLONE_DATE != claims.FORK_POINT_DATE


def _claims_pointing_at(rev: str, **overrides):
    """A stand-in ledger aimed at a commit THIS clone can reach.

    `B860`. The branch above only runs where the fork point is present, which is
    CI and not this container, and a branch nobody can drive here is a branch
    nobody can be sure of. So it is driven against a commit that is always
    reachable — this repository's own `HEAD` — with the ledger's constants
    replaced by what that commit actually says. Same function, same assertions,
    no network and no upstream history required (`Law 20`).
    """
    shown = subprocess.run(
        ["git", "show", "-s", "--format=%aI%n%cI%n%s", rev],
        cwd=str(ROOT), capture_output=True, text=True, check=True)
    authored, _committed, subject = shown.stdout.strip().split("\n", 2)
    values = dict(
        FORK_POINT=rev,
        FORK_POINT_SUBJECT=subject.strip(),
        FORK_POINT_DATE=authored[:10],
        FORK_CLONE_DATE="1970-01-01",
        MEASURED_ON="1970-01-01",
    )
    values.update(overrides)
    return SimpleNamespace(**values)


def test_a_reachable_fork_point_is_confirmed_against_the_commit():
    """The `then` branch, driven."""
    test_the_fork_point_confirms_its_own_date_where_the_history_reaches_it(
        _claims_pointing_at("HEAD"))


def test_a_reachable_fork_point_with_the_wrong_date_fails():
    """And it is a check, not a formality."""
    with pytest.raises(AssertionError, match="FORK_POINT_DATE says"):
        test_the_fork_point_confirms_its_own_date_where_the_history_reaches_it(
            _claims_pointing_at("HEAD", FORK_POINT_DATE="1999-12-31"))


def test_a_reachable_fork_point_that_is_a_different_commit_fails():
    """The subject is checked too: a ref that moved is not the fork point."""
    with pytest.raises(AssertionError, match="different commit"):
        test_the_fork_point_confirms_its_own_date_where_the_history_reaches_it(
            _claims_pointing_at("HEAD", FORK_POINT_SUBJECT="not this commit"))


# --------------------------------------------------------------------------
# `B349` — the day the fork began, against the commit that began it
# --------------------------------------------------------------------------


def test_the_first_commit_confirms_the_day_the_fork_began(claims, cwd=ROOT):
    """`FORK_CLONE_DATE` used to be the one fork date nothing could check — *"no
    commit records the day a clone was taken"*. One does: the first commit this
    repository made of its own, `a4c44567`, which the integrator read on the
    owner's machine on 2026-10-02 as `2026-08-23 16:37:07 -0800` — the date
    `git log` prints by default, the **author** date, and so the one read here.

    That is 2026-08-24 in UTC and 2026-08-23 where it was made, and the ledger
    states the UTC date, labelled as such. So this compares the UTC date —
    wherever the history reaches the commit (CI checks out with
    `fetch-depth: 0`), and falls back to the label where it does not, exactly as
    the fork-point test above does for `b4d1293`.
    """
    proc = subprocess.run(["git", "cat-file", "-t", claims.FORK_FIRST_COMMIT],
                          cwd=str(cwd), capture_output=True, text=True)
    if proc.returncode != 0:
        # This container's clone begins at a snapshot import: a reading taken
        # elsewhere, labelled as one.
        assert claims.FORK_CLONE_DATE and claims.FORK_FIRST_COMMIT
        return
    shown = subprocess.run(["git", "show", "-s", "--format=%aI", claims.FORK_FIRST_COMMIT],
                           cwd=str(cwd), capture_output=True, text=True, check=True)
    authored = datetime.fromisoformat(shown.stdout.strip())
    in_utc = authored.astimezone(timezone.utc).date().isoformat()
    assert in_utc == claims.FORK_CLONE_DATE, (
        f"FORK_CLONE_DATE says {claims.FORK_CLONE_DATE}; {claims.FORK_FIRST_COMMIT} "
        f"was authored {authored.isoformat()}, which is {in_utc} in UTC")


@pytest.fixture(scope="module")
def a_first_commit_made_in_california(tmp_path_factory):
    """A repository whose only commit carries `a4c44567`'s own timestamp — a
    date that is the 23rd where it was made and the 24th in UTC, which is the
    whole reason the ledger says *UTC*."""
    repo = tmp_path_factory.mktemp("first-commit")
    env = dict(os.environ, GIT_AUTHOR_DATE="2026-08-23T16:37:07-08:00",
               GIT_COMMITTER_DATE="2026-08-23T16:37:07-08:00",
               GIT_AUTHOR_NAME="probe", GIT_AUTHOR_EMAIL="probe@example.invalid",
               GIT_COMMITTER_NAME="probe", GIT_COMMITTER_EMAIL="probe@example.invalid")
    for argv in (["git", "init", "-q"],
                 ["git", "commit", "-q", "--allow-empty", "-m", "first"]):
        subprocess.run(argv, cwd=str(repo), env=env, check=True, capture_output=True)
    return repo


def test_a_reachable_first_commit_is_read_in_utc(a_first_commit_made_in_california):
    """The `then` branch, driven: the commit is reachable and agrees."""
    test_the_first_commit_confirms_the_day_the_fork_began(
        SimpleNamespace(FORK_FIRST_COMMIT="HEAD", FORK_CLONE_DATE="2026-08-24"),
        cwd=a_first_commit_made_in_california)


def test_the_local_date_of_the_first_commit_is_refused(a_first_commit_made_in_california):
    """And the mistake it exists to stop: *"correcting"* the date to the one the
    commit shows in its own timezone, which would put a second date on the
    same meaning."""
    with pytest.raises(AssertionError, match="2026-08-24 in UTC"):
        test_the_first_commit_confirms_the_day_the_fork_began(
            SimpleNamespace(FORK_FIRST_COMMIT="HEAD", FORK_CLONE_DATE="2026-08-23"),
            cwd=a_first_commit_made_in_california)
