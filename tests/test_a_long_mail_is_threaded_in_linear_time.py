# SPDX-License-Identifier: AGPL-3.0-or-later
"""Threading a mail takes time in step with its length, whatever is in it.

The reader opens a mail and `parse_thread` finds its quoted replies. Several of
its patterns started again at each space, tab or `<` of a long run, and Python
holds the interpreter for the whole of one match, so an ordinary-looking mail
with a few thousand spaces on one line stopped every request on the server for
as long as the match took. The time is measured against a run a tenth as long,
so a slow machine is slow at both.
"""
from __future__ import annotations

import time

import pytest

from src.email_thread_parser import parse_thread

BODIES = {
    "spaces inside a line": lambda n: (None, "Hello" + " " * n + "Ana"),
    "tabs inside a line": lambda n: (None, "Hello" + "\t" * n + "Ana"),
    "a dated line with spaces": lambda n: (None, "> hi\n2026-01-01 10:00 " + " " * n + "Ana"),
    "a dated line of words": lambda n: (None, "> hi\n2026-01-01 10:00 " + "a " * (n // 2) + "Ana"),
    "quote marks alone": lambda n: (None, "hi\n" + ">\n" * (n // 2) + "Ana"),
    "a comment naming a style": lambda n: ("<blockquote>hi<!--" + "<style " * (n // 7) + "--></blockquote>", None),
    "a line of the word on": lambda n: ("<p>On Monday x wrote:</p><p>" + "On " * (n // 3)
                                        + "</p><blockquote>hi</blockquote>", None),
    "an attribution kept apart": lambda n: ("<blockquote>" + "&lt; " * (n // 5) + "</blockquote>", None),
}


def _took(body, n):
    began = time.perf_counter()
    try:
        parse_thread(*body(n))
    except Exception:   # noqa: BLE001 — the route shows such a mail flat; this asks only how long it took
        pass
    return time.perf_counter() - began


@pytest.mark.parametrize("name", BODIES)
def test_ten_times_the_mail_takes_about_ten_times_as_long(name):
    body = BODIES[name]
    short = max(_took(body, 1_500) for _ in range(3))
    assert short < 1.0, f"{name}: {short:.2f}s for 1,500 characters"
    long = _took(body, 15_000)
    assert long < max(0.5, short * 40), f"{name}: {short:.3f}s, then {long:.2f}s for ten times the text"


def test_a_message_with_hundreds_of_nested_quotes_is_left_whole():
    began = time.perf_counter()
    assert parse_thread("<blockquote>" * 3_000 + "x", None) is None
    assert time.perf_counter() - began < 5


def test_the_replies_in_an_ordinary_mail_are_still_found():
    turns = parse_thread(None, "Fine by me.   \n\nOn Mon,  May 5, 2026 at 3:01 PM,  Bob Smith <b@y.test>  wrote:\n"
                               "> Shall we?\n>\n> On May 4, 2026, Ana <a@x.test> wrote:\n> > Lunch?\n")
    assert [t["level"] for t in turns] == [0, 1, 2]
    assert "Bob Smith" in turns[1]["meta"] and "Lunch?" in turns[2]["body_html"]
    outlook = parse_thread(None, "Ok\n\nFrom: Bob <b@y.test>\nSent: Monday\nTo: Ana\nSubject: Hi\n\nHello")
    assert [t["level"] for t in outlook] == [0, 1] and "Bob" in outlook[1]["meta"]
