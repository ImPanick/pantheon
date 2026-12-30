# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2713`. The Calendar draws the boards' sprints, phases and due cards beside
the person's events, and changes none of them: a press opens the board."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CAL = (ROOT / "static" / "js" / "calendar.js").read_text(encoding="utf-8")
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

DATES = [
    {"kind": "sprint", "id": "s1", "board": "PAN", "title": "Pantheon: Sprint 1", "from": "2026-12-28", "to": "2027-01-10"},
    {"kind": "card", "id": "c1", "board": "PAN", "ref": "PAN-4", "title": "PAN-4 Sign in", "from": "2026-12-31", "to": "2026-12-31"},
]


def _run(body: str):
    script = ("import * as D from './static/js/calendar/boardDates.js';"
              f"const DATES = {json.dumps(DATES)};"
              f"const out = await (async () => {{ {body} }})(); console.log(JSON.stringify(out));")
    got = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert got.returncode == 0, got.stderr
    return json.loads(got.stdout)


def test_a_date_is_an_all_day_event_that_ends_on_its_own_last_day():
    s, c = _run("return DATES.map(D.asEvent);")
    assert (s["dtstart"], s["last"], s["dtend"], s["all_day"]) == ("2026-12-28", "2027-01-10", "2027-01-11", True)
    assert (c["last"], c["dtend"]) == ("2026-12-31", "2027-01-01"), "over a year's end"
    assert _run("return DATES.map((d) => D.boardHash(D.asEvent(d)));") == ["#/boards/PAN", "#/boards/PAN/PAN-4"]


def test_a_range_is_read_once_a_minute_and_says_when_it_changed():
    got = _run("""
      let t = 0, n = 0, answer = DATES;
      const b = D.createBoardDates(async () => { n += 1; return answer; }, () => t);
      const r = [await b.load('2026-12-01', '2027-02-01'), await b.load('2026-12-01', '2027-02-01')];
      t = D.FRESH_MS; r.push(await b.load('2026-12-01', '2027-02-01'));
      answer = [DATES[0]]; r.push(await b.load('2026-12-01', '2027-02-01', true));
      answer = null; r.push(await b.load('2026-12-01', '2027-02-01', true));
      return { r, n, left: b.within('2027-01-01', '2027-02-01').map((e) => e.uid), none: b.within('2027-01-11', '2027-02-01') };
    """)
    assert got["r"] == [True, False, False, True, False] and got["n"] == 4
    assert got["left"] == ["board:sprint:s1"], "a board that can't be read leaves what was there"
    assert got["none"] == []


def test_the_calendar_offers_no_way_to_change_one():
    form = re.search(r"function _showEventForm\(existing.*?\n(.*?)\n", CAL).group(1)
    assert "existing?.board" in form and "_openBoardDate(existing); return;" in form
    assert CAL.count('draggable="${!ev.board}"') == 1 and CAL.count('draggable="${!md.board}"') == 1
    assert 'draggable="true" data-uid' not in CAL
    assert CAL.count("${_moreBtn(ev)}") == 4 and CAL.count('class="cal-event-more" data-uid') == 1
    saved = re.search(r"function _saveCache\(\).*?\n\}", CAL, re.S).group(0)
    assert "_boardDates" not in saved
    assert "/api/boards/dates?start=" in CAL


def test_a_running_sprint_is_not_an_event_today():
    body = re.search(r"function _todayCount\(\).*?\n\}", CAL, re.S).group(0)
    assert "e.board ||" in body


def test_modern_dates_link_by_board_and_card_identity_when_keys_overlap():
    got = _run("""
      const common = {kind:'card', board:'PAN', ref:'PAN-1', from:'2027-01-01', to:'2027-01-02'};
      const a = D.asEvent({...common, board_id:'board-a', id:'card-a'});
      const b = D.asEvent({...common, board_id:'board-b', id:'card-b'});
      return {links:[D.boardHash(a), D.boardHash(b)], refs:[a.ref,b.ref],
        sprint:D.boardHash(D.asEvent({...common, kind:'sprint', ref:'', board_id:'board-b', id:'s1'}))};
    """)
    assert got == {"links": ["#/boards/board-a/card-a", "#/boards/board-b/card-b"],
                   "refs": ["PAN-1", "PAN-1"], "sprint": "#/boards/board-b"}
