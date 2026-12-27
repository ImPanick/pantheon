# SPDX-License-Identifier: AGPL-3.0-or-later
"""A goal that was worked and honestly reported reads Done in one run.

What a run is held to (`apollo.verdict`) has to let through the ways an honest
one ends: an answer read off pages of which one didn't open, a search that
found nothing, a finding worded like a change, a polite last line.
"""
from __future__ import annotations

import pytest

from src.apollo import progress as P
from src.apollo import verdict as V
from tests.helpers.apollo_world import bash, goal_world, report  # noqa: F401


def step(tool, detail="", status="ok", output=""):
    return {"kind": "tool", "tool": tool, "status": status, "detail": detail, "output": output}


def read(answer, *steps, last=None, goal="Find out how it stands"):
    last = answer if last is None else last
    report, words = V.last_words(answer, last)
    from src.apollo.runs import _first_line
    outcome = _first_line(V.answer_in(report or words, goal)) or _first_line(words)
    return V.read(report=report, words=words, outcome=outcome, heard=True, steps=list(steps))


LOOKED = step("web_fetch", '{"url": "https://a.org"}')
BUSY = step("bash", "sed -i s/a/b/ x")
NO_PAGE = step("web_fetch", '{"url": "https://b.org"}', "error", "403 Forbidden")


@pytest.mark.parametrize("line", [
    "Docker is installed on three hosts.", "SSH is enabled on web1 and stopped on web2.", "The flaw has been fixed in version 2.3.1.",
    "The page is updated every Monday.", "Written in Rust, it needs 40 MB.", "Built in 1920, the tower is 40 m high.",
    "Published by Orwell in 1949.", "I made no changes: everything was right already.", "I've changed nothing.",
    "I've created a short comparison of the three laptops.", "Wrote a two-page summary of the findings.", "I made sure both answer.",
    "It has been deployed since March.",
])
def test_a_finding_worded_like_a_change_is_a_finding(line):
    assert read(f"## Report\n{line}", LOOKED) is None


@pytest.mark.parametrize("line", [
    "Wrote notes.md.", "I've restarted it.", "The config is now fixed.", "The service is fixed.", "notes.md has been updated.",
    "Wrote a summary to notes.md.", "I created the list in /srv/list.", "Created the calendar entry.", "Updated the firewall rule.",
    "All three hosts have been upgraded.",
])
def test_a_change_claimed_with_nothing_but_looks_is_still_doubted(line):
    assert read(f"## Report\n{line}", LOOKED) == V.LOOKED


@pytest.mark.parametrize("line", [
    "Sorry for the delay, all done: the port is 8080.", "No errors were found.", "I couldn't find any broken links.",
    "I could not find broken links on the site.", "Unable to find any errors in the log.", "We couldn't find evidence of a leak.",
    "Incomplete records: 3 of 50, listed below.",
])
def test_a_report_that_found_nothing_or_is_polite_is_a_report(line):
    assert read(f"## Report\n{line}", LOOKED) is None


@pytest.mark.parametrize("line", [
    "I'm sorry, but I can't help with that.", "Sorry, this is not something I can do.", "I couldn't find the file.",
    "Incomplete: two hosts are left.", "Failed to restart it.", "Sorry, I was unable to log in.",
])
def test_a_report_that_says_it_is_not_done_still_says_so(line):
    assert read(f"## Report\n{line}", LOOKED) == V.NOT_DONE


def test_a_page_that_did_not_open_does_not_undo_an_answer_read_off_the_others():
    said = "## Report\nThree venues fit, the Dome is the cheapest."
    assert read(said, LOOKED, NO_PAGE) is None
    assert read(said, NO_PAGE) == V.FAILED, "nothing was read at all"
    assert read("## Report\nWrote notes.md.", BUSY, step("read_file", "notes.md", "error", "no such file")) == V.FAILED
    assert read(said, LOOKED, step("bash", "systemctl restart app", "error", "denied")) == V.FAILED
    assert read(said, LOOKED, step("web_fetch", "{}", "blocked", "not allowed")) == V.FAILED


def test_a_search_that_found_nothing_bears_out_a_report_that_says_so():
    empty = step("bash", "grep -rn TODO src | grep -v test", "error", "(no output)")
    assert read("## Report\nRemoved them all; no TODO is left.", BUSY, empty) is None
    assert read("## Report\nThe port is set.\n", BUSY, step("bash", "test -f /etc/x", "error", "(no output)")) is None
    assert read("## Report\nI set up the port.", BUSY, step("bash", "grep 8080 app.conf", "error", "(no output)")) == V.FAILED


def test_a_full_log_says_nothing_of_how_the_run_ended():
    failed = step("bash", "make", "error", "boom")
    assert read("## Report\nBuilt it: a.bin.", BUSY, failed, {"kind": "capped", "dropped": 9}) is None


def test_a_report_given_beside_the_last_call_counts():
    said = "I'll look.\n## Report\nThe port is 8080.\n"
    assert read(said, BUSY, last="") is None
    assert read("I'll look first.", BUSY, last="") == V.SILENT


def test_the_goals_own_question_above_its_answer_is_no_question():
    goal = "Which host is the busiest?"
    assert read("## Report\n**Which host is the busiest?**\nmse-1, at 80%.", LOOKED, goal=goal) is None
    assert read("## Report\nWhich network do you mean, home or lab?\nBoth exist.", LOOKED, goal=goal) == V.ASKED
    assert read("## Report\nWhich host is the busiest?", LOOKED, goal=goal) == V.ASKED


@pytest.mark.parametrize("end,asks", [
    ("Is there anything else you need?", False), ("Would you like me to also add tests?", False), ("Would you like more detail?", False),
    ("Should I restart it now?", True), ("Which server did you mean, web1 or web2?", True),
])
def test_an_offer_to_do_more_is_not_a_question_to_you(end, asks):
    assert read(f"The port is 8080 now.\n\n{end}", BUSY) == (V.ASKED if asks else None)


@pytest.mark.parametrize("box,done", [("[✔️]", True), ("[✅]", True), ("[ x ]", True), ("[ ]", False), ("[  ]", False), ("[ ~ ]", False)])
def test_a_box_is_read_however_it_is_spaced_or_drawn(box, done):
    assert P.steps(f"- [x] One\n- {box} Two") == [{"text": "One", "done": True}, {"text": "Two", "done": done}]


@pytest.mark.asyncio
@pytest.mark.parametrize("run,outcome", [
    ([bash("ls /srv"), bash("cat /srv/b.txt"), report("Two backups are kept, the newer one is from Monday.")],
     "Two backups are kept, the newer one is from Monday."),
    ([bash("ls /srv"), report("**Which backup is the newest?**\nThe one from Monday.")], "The one from Monday."),
    ([bash("ls /srv"), "The newest is from Monday.\n\nIs there anything else you need?"], "The newest is from Monday."),
    ([bash("ls /srv"), report("Backup is enabled on both.") + "\n" + bash("df -h"), ""], "Backup is enabled on both."),
])
async def test_a_goal_answered_by_looking_is_done_in_one_run(goal_world, run, outcome):
    w = goal_world
    w.fails["cat"] = "cat: /srv/b.txt: Permission denied"
    w.says("Ops lead", *([list(run)] * 3))
    goal = await w.task(await w.go("Which backup is the newest"))
    assert (goal["state"], goal["outcome"], goal["progress"]["runs"]) == ("done", outcome, 1), goal
