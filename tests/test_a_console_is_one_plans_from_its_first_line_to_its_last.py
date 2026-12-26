# SPDX-License-Identifier: AGPL-3.0-or-later
"""A plan that types on a console signs in and out of it for each step, each check
and the way back. In between nobody else gets on: a console somebody took there
could not be put back (`consoles.kept_for`)."""
import pytest

from console_bench import bench, run, world  # noqa: F401
from src import console_trials as T
from src import consoles as C
from src import infra_plan as P
from test_a_console_change_is_rehearsed_shown_and_taken_back import ready  # noqa: F401


def _someone_tries(ready, monkeypatch):  # noqa: F811
    """A person who opens the console between the step and its check."""
    real, met = T.saw, []

    async def saw(c, *a, **kw):
        assert not C._open
        try:
            await C.person_open("ada", ready.ids[c.name])
        except C.ConsoleRefused as e:
            met.append(e.sentence)
        return await real(c, *a, **kw)
    monkeypatch.setattr(T, "saw", saw)
    return met


def test_nobody_gets_on_between_a_step_and_its_check(ready, monkeypatch):  # noqa: F811
    met = _someone_tries(ready, monkeypatch)
    # Not through the tool's own bind of the work, which a person's press has none of.
    monkeypatch.setattr(C, "person_open", _elsewhere(C.person_open))
    assert ready.call("rehearse")["exit_code"] == 0
    got = ready.call("change")
    assert got["exit_code"] == 0, got
    assert ["A rehearsal is on" in met[0], "Apollo is on" in met[1]] == [True, True]
    run(P.put_back("ada", got["infra_plan"]))
    assert "   description old" in ready.state("Switch")["config"] and not C._kept


def _elsewhere(fn):
    """`fn` as another request runs it: with none of this one's context."""
    import asyncio
    import contextvars
    empty = contextvars.Context()

    def go(*a):
        return asyncio.get_running_loop().create_task(fn(*a), context=empty)
    return go


@pytest.mark.parametrize("which", ["change", "rehearse"])
def test_a_console_somebody_is_on_is_said_before_anything_is_typed(ready, which):  # noqa: F811
    if which == "change":
        assert ready.call("rehearse")["exit_code"] == 0
    n = len(ready.typed("Spare"))
    C._open[C.load("ada", ready.ids["Switch"]).port_key] = "ada"
    try:
        got = ready.call(which)
    finally:
        C._open.clear()
    assert got["exit_code"] == 1 and "ada is on that console now" in str(got), got
    assert ready.typed() == [] and len(ready.typed("Spare")) == n and not C._kept
    assert P.listing(ready.db, "ada") == []
