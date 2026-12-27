# SPDX-License-Identifier: AGPL-3.0-or-later
"""A board shows All, Suggested or Scheduled, and every card wears a progress ring.

The owner, 2026-12-10, with a picture of Claude Duet's own task list: "So -
don't leech it 1 for 1 or anything but I want heavy inspiration from your own
taskboard here... to include the "ALL | Suggested | Scheduled" for the Apollo
taskboard. I want to also have the progress circle indicative of the current
progress of the tasker.. etc."

Checked here, the pure half under node (`boardsModel.js`):
  * Suggested is what Apollo or an agent put forward that nobody started (a
    waiting proposal, or a card an issue, a plan, QA or an agent filed still in
    Inbox, Backlog or Ready); a card a goal holds, or past Ready, is not;
  * Scheduled is a card with a due date that is not done, soonest first;
  * the columns and the list keep only what the switch shows, and the counts
    beside All, Suggested and Scheduled are the live cards in each;
  * the ring fills with finished steps (the goal's plan while a goal holds the
    card and kept one, else the card's checklist), reads full in Review and
    Done, is a short arc while working with no steps, dotted while idle, and
    says the state in words with the next step, the goal's question first;
  * a drawer folds two or more finished steps before the first open one into
    one "N earlier steps" line;
and the view: the switch, the layouts, the rows, the rings built node by node
(never markup), the choice kept between visits, and the theme's colours.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "static" / "js"
VIEW_JS = (JS / "boardsView.js").read_text(encoding="utf-8")
CSS = (ROOT / "static" / "cockpit.css").read_text(encoding="utf-8")

needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")


def _run(expr: str):
    script = ("import * as B from './static/js/boardsModel.js';"
              f"const V = {json.dumps(VIEW)};"
              f"console.log(JSON.stringify({expr}));")
    out = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT,
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


COLS = [{"id": k, "name": k, "kind": k, "wip_limit": None}
        for k in ("inbox", "backlog", "ready", "in_progress", "review", "done")]


def _card(n, column, **kw):
    base = {"id": f"c{n}", "ref": f"PAN-{n}", "number": n, "title": f"Card {n}", "column_id": column,
            "rank": n, "labels": [], "kind": "task", "priority": "none", "source": "person",
            "acceptance": [], "updated_at": f"2026-12-10T0{n % 10}:00:00Z"}
    base.update(kw)
    return base


VIEW = {"columns": COLS, "cards": [
    _card(1, "inbox", source="issue"),                                    # suggested: an issue, untouched
    _card(2, "ready", proposal={"lead": "ops", "plan": "x", "why": "Fits the ops lead"}),  # suggested: waits for a press
    _card(3, "backlog", source="plan", due="2026-12-20T00:00:00"),       # suggested and scheduled
    _card(4, "in_progress", source="qa",                                  # started: not suggested
          goal={"id": "g4", "state": "working", "steps": [
              {"text": "a", "done": True}, {"text": "b", "done": True},
              {"text": "c", "done": False}, {"text": "d", "done": False}], "next_step": "Run the tests"}),
    _card(5, "review", due="2026-12-12T00:00:00"),                        # scheduled; full ring
    _card(6, "done", due="2026-12-11T00:00:00"),                          # done: never scheduled
    _card(7, "inbox"),                                                    # a person's own card
    _card(8, "ready", source="agent", archived=True),                     # archived: nowhere
    _card(9, "in_progress", goal={"id": "g9", "state": "needs_you", "question": "Which port?", "steps": []},
          acceptance=[{"text": "x", "done": True}, {"text": "y", "done": False}], flag="needs_you"),
    _card(10, "in_progress", goal={"id": "g10", "state": "working", "steps": []}),
]}


@needs_node
def test_suggested_is_what_was_put_forward_and_not_started():
    got = _run("V.cards.filter((c) => B.suggested(c, V)).map((c) => c.number)")
    assert got == [1, 2, 3]


@needs_node
def test_scheduled_is_a_due_date_not_done_soonest_first():
    assert _run("V.cards.filter((c) => B.scheduled(c, V)).map((c) => c.number)") == [3, 5]
    assert _run("B.rows(V, '', '', 'scheduled').map((r) => r.card.number)") == [5, 3]


@needs_node
def test_the_columns_and_the_list_keep_only_what_the_switch_shows():
    lanes = _run("B.lanes(V, '', '', 'suggested').map((l) => [l.column.kind, l.cards.map((c) => c.number)])")
    assert dict(lanes) == {"inbox": [1], "backlog": [3], "ready": [2], "in_progress": [], "review": [], "done": []}
    # a lane's count stays the column's own, for its WIP meter
    assert _run("B.lanes(V, '', '', 'suggested').find((l) => l.column.kind === 'inbox').count") == 2
    assert _run("B.lanes(V, '', '', 'all').flatMap((l) => l.cards).length") == 9
    assert _run("B.showCounts(V)") == {"all": 9, "suggested": 3, "scheduled": 2, "stage": 0}
    # the filter still narrows inside a switch
    assert _run("B.rows(V, 'Card 3', '', 'suggested').map((r) => r.card.number)") == [3]


@needs_node
def test_the_list_puts_what_waits_on_you_first_and_done_last():
    order = _run("B.rows(V, '', '', 'all').map((r) => r.card.number)")
    assert order[:2] == [9, 2]            # needs an answer, then a proposal waiting for a press
    assert order[-1] == 6                 # done sinks


@needs_node
def test_the_ring_fills_with_finished_steps_and_says_the_state():
    p = _run("Object.fromEntries(V.cards.map((c) => [c.number, B.progress(c, V)]))")
    assert p["4"]["share"] == 0.5 and p["4"]["tone"] == "working" and p["4"]["next"] == "Run the tests"
    assert (p["4"]["done"], p["4"]["total"]) == (2, 4)          # the goal's plan, not the empty checklist
    assert p["9"]["tone"] == "needs" and p["9"]["words"] == "Needs input" and p["9"]["next"] == "Which port?"
    assert p["9"]["share"] == 0.5                                # no goal steps: the card's checklist
    assert p["5"]["share"] == 1 and p["5"]["tone"] == "review" and p["5"]["words"] == "Ready for review"
    assert p["6"]["share"] == 1 and p["6"]["tone"] == "done"
    assert p["10"]["share"] is None and p["10"]["tone"] == "working"   # working with no steps: a turning arc
    assert p["7"]["tone"] == "idle" and p["7"]["dotted"] is True and p["7"]["share"] == 0
    assert p["2"]["tone"] == "needs" and p["2"]["words"] == "Proposed" and p["2"]["next"] == "Fits the ops lead"


@needs_node
def test_a_drawer_folds_the_finished_run_into_one_line():
    steps = [{"text": t, "done": d} for t, d in (("a", True), ("b", True), ("c", True), ("d", False), ("e", False))]
    got = _run(f"B.foldSteps({json.dumps(steps)})")
    assert got["earlier"] == 3 and [s["text"] for s in got["shown"]] == ["d", "e"]
    assert got["shown"][0]["current"] is True and got["shown"][1]["current"] is False
    one = _run("B.foldSteps([{text: 'a', done: true}, {text: 'b', done: false}])")
    assert one["earlier"] == 0 and [s["current"] for s in one["shown"]] == [False, True]


@needs_node
def test_times_read_short():
    now = "Date.parse('2026-12-10T19:00:00Z')"
    assert _run(f"['2026-12-10T13:00:00Z', '2026-12-08T19:00:00Z', '2026-11-20T00:00:00Z', '2026-12-10T18:58:00Z'].map((t) => B.ago(t, {now}))") == ["6h", "2d", "2w", "2m"]
    got = _run(f"['2026-12-08', '2026-12-10', '2026-12-11', '2026-12-24'].map((d) => B.dueWords(d, {now}).text)")
    assert got == ["Overdue 2d", "Today", "Tomorrow", "Dec 24"]


def test_the_view_has_the_switch_the_layouts_and_keeps_the_choice():
    assert "BM.SHOWS.map(" in VIEW_JS and "'Show'" in VIEW_JS and "'Layout'" in VIEW_JS
    assert "BM.lanes(view, filter, me(), showing)" in VIEW_JS and "BM.rows(view, filter, me(), showing)" in VIEW_JS
    assert "BM.showCounts(view)" in VIEW_JS
    assert "_stored('show', 'all'" in VIEW_JS and "_stored('layout', 'columns'" in VIEW_JS
    assert "_store('show', v)" in VIEW_JS and "_store('layout', v)" in VIEW_JS
    assert "BM.dueWords(c.due)" in VIEW_JS and "BM.ago(" in VIEW_JS


def test_the_ring_is_on_cards_rows_and_steps_and_is_never_markup():
    for where in ("'bd-card-ring'", "'bd-row-ring'", "'bd-step-ring'"):
        assert where in VIEW_JS, where
    assert "BM.foldSteps(g.steps)" in VIEW_JS and "earlier step" in VIEW_JS
    assert "document.createElementNS(SVG_NS, tag)" in VIEW_JS
    assert VIEW_JS.count(".innerHTML") == 1


def test_the_ring_and_the_rows_wear_the_themes_colours():
    for rule in ("html.cockpit .bd-ring.is-review, html.cockpit .bd-ring.is-done { --bd-r: var(--ck-ok); }",
                 "html.cockpit .bd-ring.is-needs { --bd-r: var(--ck-warn); }",
                 "html.cockpit .bd-ring.is-stuck { --bd-r: var(--ck-danger); }",
                 "html.cockpit .bd-ring.is-working { --bd-r: var(--ck-accent); }",
                 "html.cockpit .bd-row-state.is-needs { color: var(--ck-warn-text); }"):
        assert rule in CSS, rule
    assert "--ck-ok-text: color-mix(in oklab, var(--ck-ok) 78%, #fff);" in CSS
    assert "--ck-ok-text: color-mix(in oklab, var(--ck-ok) 78%, #000);" in CSS
    # a list that scrolls keeps its rows at their own height; a turning arc stops for reduced motion
    assert "html.cockpit .bd-list > * { flex-shrink: 0; }" in CSS
    assert "html.cockpit .bd-ring.is-busy svg { animation: none; }" in CSS
