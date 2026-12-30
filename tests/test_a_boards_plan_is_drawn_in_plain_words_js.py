# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a board's plan says on the page (`B2712`, `static/js/boardsPlanModel.js`).

The owner, 2026-12-24: "Im not super versed in this so idk what all of these
are". So the words explain themselves where they are met, and a board that
isn't worked in sprints or phases shows what it always did. The pure half is
run under node; the view's half is checked to be wired to it and to the routes.
"""
from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.helpers.source_text import blank_text

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "static" / "js"
PLAN = (JS / "boardsPlan.js").read_text(encoding="utf-8")
VIEW = (JS / "boardsView.js").read_text(encoding="utf-8")

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
NOW = "Date.UTC(2026, 11, 24, 12)"


def _run(expr: str):
    script = ("import * as P from './static/js/boardsPlanModel.js';"
              "import * as B from './static/js/boardsModel.js';"
              f"console.log(JSON.stringify({expr}));")
    out = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT,
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _stage(i, state, **kw):
    return {"id": f"s{i}", "kind": "sprint", "name": f"Sprint {i}", "state": state, "position": i, "days": 14,
            "from": "2026-12-21", "to": "2027-01-03", "total": 0, "done": 0, "doing": 0, "points": 0, "points_done": 0,
            "unit": "cards", "late_days": 0, "slip_days": 0, "days_left": None, "goal": None, **kw}


def _card(n, column="backlog", **kw):
    return {"id": f"c{n}", "ref": f"PAN-{n}", "number": n, "title": f"Card {n}", "column": column,
            "column_id": f"col-{column}", "rank": n, "kind": "task", "labels": [], "priority": "none", **kw}


COLS = [{"id": f"col-{k}", "kind": k, "name": k} for k in ("inbox", "backlog", "ready", "in_progress", "review", "done")]
AGILE = {"method": "agile", "columns": COLS, "pace": {"sprints": 2, "points": 10, "cards": 4}, "stages": [
    _stage(1, "done", **{"from": "2026-12-07", "to": "2026-12-20", "total": 1, "done": 1}),
    _stage(2, "active", total=4, done=1, points=10, points_done=3, unit="points", days_left=10, goal="Sign-in works"),
    _stage(3, "planned", **{"from": "2027-01-04", "to": "2027-01-17"}, over_pace=True, points=20, unit="points", total=6),
], "cards": [
    _card(1, kind="epic", title="People can sign in",
          epic={"state": "doing", "total": 2, "done": 1, "points": 8, "points_done": 3, "unit": "points"}),
    _card(2, "ready", stage_id="s2", parent_id="c1", kind="story"),
    _card(3, "done", stage_id="s2", parent_id="c1", kind="story"),
    _card(4, stage_id="s3"), _card(5), _card(6, "done"), _card(7, "done", stage_id="s1"),
]}
FLOW = {"method": "flow", "columns": COLS, "stages": [], "cards": [_card(1), _card(2, "ready")]}


def _j(x):
    return json.dumps(x)


def test_every_word_on_the_buddys_list_says_what_it_is():
    terms, asks = _run("[P.TERMS, P.ASKS]")
    assert set(terms) == set(asks) and {"epic", "story", "sprint", "phase"} <= set(terms)
    names = {v: line for v, _n, line in _run("P.METHODS")}
    assert set(names) == {"flow", "agile", "waterfall"} and all(names.values())
    for term in terms:
        assert f"explain('{term}'" in PLAN or f"TERMS.{term}" in PLAN or term in ("sprint", "phase"), term
    assert "explain(word, box)" in PLAN and "explain(word, h)" in PLAN, "sprint and phase, by the board's own word"


def test_a_flow_board_shows_what_it_did():
    v = _j(FLOW)
    assert _run(f"P.nowLine({v})") is None and _run(f"P.timeline({v})") is None and _run(f"P.stageWord({v})") == ""
    assert _run(f"B.showCounts({v})")["all"] == 2
    assert [s["id"] for s in _run(f"P.sections({v})")] == ["loose"]
    assert _run(f"P.methodOf({_j({**FLOW, 'method': None})})") == "flow"


def test_the_line_over_the_board_says_what_runs_and_the_one_thing_to_press():
    n = _run(f"P.nowLine({_j(AGILE)}, {NOW})")
    assert (n["title"], n["when"], n["goal"]) == ("Sprint 2", "10 days left", "Sign-in works")
    assert n["sum"]["words"] == "1 of 4 cards done" and n["sum"]["points"] == "3 of 10 points"
    assert n["act"] == {"do": "finish", "words": "Finish Sprint 2"} and not n["ready"]
    late = {**AGILE, "stages": [_stage(2, "active", total=4, done=1, late_days=2)]}
    n = _run(f"P.nowLine({_j(late)}, {NOW})")
    assert n["late"] and n["ready"] and n["when"] == "2 days over" and "is over" in n["note"]
    empty = {**AGILE, "stages": [_stage(1, "planned")]}
    n = _run(f"P.nowLine({_j(empty)}, {NOW})")
    assert n["act"]["do"] == "plan" and "Put cards in Sprint 1" in n["note"], "an empty sprint can't start"


def test_a_phase_with_work_left_offers_no_finish_and_a_late_plan_says_by_how_much():
    def fall(**kw):
        a = {**_stage(1, "active", **kw), "kind": "phase", "name": "Design"}
        z = {**_stage(2, "planned", slip_days=4, **{"to": "2027-02-01"}), "kind": "phase", "name": "Launch"}
        return _run(f"P.nowLine({_j({**AGILE, 'method': 'waterfall', 'stages': [a, z]})}, {NOW})")
    n = fall(total=2, done=1, days_left=3)
    assert n["act"] is None and n["note"] == "Launch now ends Feb 1, 2027, 4 days later than planned."
    n = fall(total=2, done=2, days_left=3)
    assert n["act"]["words"] == "Finish Design and open Launch" and n["ready"]


def test_epics_stay_out_of_the_columns_and_the_list():
    v = _j(AGILE)
    lanes = _run(f"B.lanes({v}, '', '', 'all')")
    ids = [c["id"] for lane in lanes for c in lane["cards"]]
    assert "c1" not in ids and next(x for x in lanes if x["column"]["kind"] == "backlog")["count"] == 2
    assert all(r["card"]["id"] != "c1" for r in _run(f"B.rows({v})"))
    assert _run(f"B.showCounts({v})") == {"all": 6, "suggested": 0, "scheduled": 0, "stage": 2}
    assert {r["card"]["id"] for r in _run(f"B.rows({v}, '', '', 'stage')")} == {"c2", "c3"}


def test_the_plan_runs_from_the_running_sprint_to_the_backlog_to_the_record():
    secs = _run(f"P.sections({_j(AGILE)})")
    assert [s["id"] for s in secs] == ["s2", "s3", "backlog", "s1"]
    assert [c["id"] for c in secs[2]["cards"]] == ["c5"], "a done card in no sprint isn't waiting for one"
    assert secs[0]["into"] == {"stage_id": "s2"} and secs[2]["into"] == {"stage_id": None} and secs[3]["into"] is None
    flow = {**AGILE, "method": "flow", "stages": []}
    assert [s["id"] for s in _run(f"P.sections({_j(flow)})")] == ["c1", "loose"]
    assert _run(f"P.paceNote({_j(AGILE['stages'][2])}, {_j(AGILE)})").startswith("More than usual: this board finishes about 10")


def test_the_timeline_and_the_burndown_measure_days_and_points():
    tl = _run(f"P.timeline({_j(AGILE)}, {NOW})")
    assert [round(r["left"]) for r in tl["rows"]] == [0, 33, 67] and 40 < tl["today"] < 42
    s = _stage(2, "active", total=3, points=10, unit="points",
               burn=[{"day": "2026-12-21", "left": 10}, {"day": "2026-12-22", "left": 7}, {"day": "2026-12-23", "left": 7}])
    d = _run(f"P.burndown({_j(s)}, 130, 100)")
    assert [(p["x"], p["y"]) for p in d["line"]] == [(0, 0), (10, 30), (20, 30)] and d["last"]["left"] == 7
    assert _run(f"P.burndown({_j({**s, 'burn': s['burn'][:1]})})") is None, "one day is no line"


def test_the_month_lays_what_overlaps_on_its_own_row_and_counts_what_does_not_fit():
    v = {**AGILE, "cards": [_card(i, due="2026-12-24T00:00:00Z", starts="2026-12-23T00:00:00Z" if i == 1 else None)
                            for i in range(1, 7)]}
    weeks = _run(f"P.weeks(P.dated({_j(v)}), {{year: 2026, month: 11}}, {{sunday: true, rows: 4, now: {NOW}}})")
    assert weeks[0]["days"][0]["day"] == "2026-11-29" and len(weeks) == 5
    w = next(x for x in weeks if any(d["today"] for d in x["days"]))
    assert w["bars"][0]["title"] == "Sprint 1" and w["bars"][0]["span"] == 1 and w["bars"][0]["ends"]
    one = next(b for b in w["bars"] if b["id"] == "c1")
    assert (one["col"], one["span"]) == (4, 2)
    by = {}
    for b in w["bars"]:
        for i in range(b["col"], b["col"] + b["span"]):
            assert (i, b["slot"]) not in by, "two bars on one row of one day"
            by[(i, b["slot"])] = b["id"]
    assert w["more"] == {"2026-12-24": 3}
    monday = _run(f"P.weeks([], {{year: 2026, month: 11}}, {{sunday: false, now: {NOW}}})")
    assert monday[0]["days"][0]["day"] == "2026-11-30"


def test_a_card_moved_on_the_calendar_keeps_its_length():
    assert _run("P.moveDates({due: '2026-12-10T00:00:00Z', starts: '2026-12-08T00:00:00Z'}, '2026-12-31')") \
        == {"due": "2026-12-31", "starts": "2026-12-29"}
    assert _run("P.moveDates({due: null}, '2026-12-31')") == {"due": "2026-12-31"}


def test_a_story_is_written_in_its_usual_words():
    assert _run("P.storyWords({who: 'As a member', want: 'I want to reset my password.', so: 'so that I get back in'})") \
        == "As a member, I want to reset my password, so that I get back in."
    assert _run("P.storyWords({who: 'x'})") == ""
    assert _run("P.lines('- One\\n\\n2. Two\\n Three')") == ["One", "Two", "Three"]


def test_an_epic_says_where_it_is():
    e = {"state": "draft", "total": 6, "done": 0}
    assert _run(f"P.epicWords({_j(e)})") == "Plan waiting for you · 6 stories planned"
    assert _run("P.epicWords({state: 'doing', total: 3, done: 1})") == "1 of 3 stories done"
    assert _run("P.epicWords({state: 'empty', total: 0, done: 0})") == "No stories yet"
    from src.boards import tool
    assert set(_run("P.EPIC_WORDS")) == set(tool.EPIC_WORDS), "the page and Apollo know the same states"


def test_the_view_seats_the_plan_and_writes_no_markup():
    assert "createPlan({" in VIEW and "plan.drawPlan(planEl)" in VIEW and "plan.drawCalendar(calEl)" in VIEW
    assert "innerHTML" not in blank_text(PLAN)
    assert _run("B.LAYOUTS") == ["columns", "list", "plan", "calendar"]
    assert re.findall(r"\['(columns|list|plan|calendar)', '", VIEW) == ["columns", "list", "plan", "calendar"]


def test_every_planning_route_has_its_press():
    for bit in ("/stages/${enc(stage.id)}`", "/stages/${enc(stage.id)}/start`", "/stages/${enc(stage.id)}/finish`", "/stages`", "method: 'DELETE'", "/plan`"):
        assert bit in PLAN, bit
    assert "method: way.method()" in VIEW and "fields.method = way.method()" in VIEW


def test_the_way_of_working_and_the_kinds_are_the_servers():
    from src.boards import planning, service
    assert [m[0] for m in _run("P.METHODS")] == list(planning.METHODS)
    assert _run("B.KINDS") == list(service.CARD_KINDS)


def _fixture_month_probe(today, *, navigates=True):
    tree = ast.parse((ROOT / "tests/test_a_board_plans_in_a_browser.py").read_text())
    script = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                  and any(isinstance(t, ast.Name) and t.id == "_SCRIPT" for t in n.targets))
    start = script.index("  const showDatedMonth =")
    helper = script[start:script.index("  const api =", start)]
    return _run("(await (async () => {" + f"const anchor = {_j(today)}; const navigates = {_j(navigates)};" + r"""
      const now = Date.parse(anchor + 'T12:00:00Z');
      const day = n => P.ymd(now + n * 86400000);
      let month = P.monthOf(anchor), clicks = 0;
      const title = { innerText: async () => P.monthWords(month) };
      const calendar = {
        locator: selector => { if (selector !== '.bd-cal-h .bd-plan-t') throw Error(selector); return title; },
        getByRole: (role, opts) => {
          if (role !== 'button' || opts.name !== 'The month after' || opts.exact !== true) throw Error('wrong control');
          return {click: async () => { clicks++; if (navigates) month = P.stepMonth(month, 1); }};
        },
      };
      const page = {locator: selector => { if (selector !== '#boards-page .bd-calendar') throw Error(selector); return calendar; }};
      const items = [
        {id:'s1', kind:'sprint', title:'Sprint 1', from:day(-6), to:day(7), state:'active'},
        {id:'c1', kind:'card', title:'Sign out everywhere', from:day(5), to:day(7), state:'open'},
      ];
      const bars = m => [...new Set(P.weeks(items, m, {sunday:false, now}).flatMap(w => w.bars.map(b => b.title)))];
      const before = bars(month);
""" + helper + r"""
      const focus = await showDatedMonth(day(5));
      return {focus, clicks, before, after:bars(month)};
    })())""")


@pytest.mark.parametrize("today, initially_visible", [
    ("2026-12-24", True), ("2026-12-29", True), ("2026-12-30", False),
    ("2027-01-31", False), ("2028-02-28", True),
])
@pytest.mark.parametrize("zone", ["UTC", "Pacific/Kiritimati", "America/Anchorage"])
def test_the_browser_fixture_selects_its_actual_dated_month(today, initially_visible, zone, monkeypatch):
    monkeypatch.setenv("TZ", zone)
    got = _fixture_month_probe(today)
    assert ("Sign out everywhere" in got["before"]) is initially_visible
    assert got["focus"]["shown"] == got["focus"]["expected"]
    assert got["clicks"] == (0 if got["focus"]["initial"] == got["focus"]["expected"] else 1)
    assert set(got["after"]) == {"Sprint 1", "Sign out everywhere"}


def test_the_fixture_does_not_claim_a_month_control_moved_when_it_did_not():
    got = _fixture_month_probe("2026-12-30", navigates=False)
    assert got["clicks"] == 1
    assert got["focus"]["shown"] != got["focus"]["expected"]
    assert "Sign out everywhere" not in got["after"]
