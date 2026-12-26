# SPDX-License-Identifier: AGPL-3.0-or-later
"""A file edited together keeps every change once, whoever made it and when.

What a terminal wrote a moment before the editor's own save stays. A person's
save while an agent's tool runs is not counted twice when the tool ends. Two
windows that open a file at the same moment get the same text back. Text one
person has not saved is theirs: someone else closing the file does not throw
it away. And a big file with many alike lines is compared quickly, so nobody
else waits for it.

Driven: the live document over an in-memory workstation, and the routes over a
real one for a shared project.
"""

from __future__ import annotations

import asyncio
import random
import time

import pytest

from src import code_live as LV
from test_people_and_agents_edit_one_file_live import _Disk
from test_unsaved_text_outlives_a_restart import _fresh, _restart, _type  # noqa: F401  (fixture and helpers)

PATH = "/p/a.txt"


async def _join(disk, who, cid, **more):
    return await LV.join(disk, "acct", PATH, user=who, name=who, client_id=cid, **more)


async def _push(who, cid, version, at, text, length):
    got = await LV.push("acct", PATH, user=who, client_id=cid, version=version, updates=_type(cid, at, text, length))
    assert got["ok"], got


def test_a_terminals_write_just_before_an_autosave_is_kept(monkeypatch):
    monkeypatch.setattr(LV, "FLUSH_DELAY_S", 0.05)

    async def go():
        disk = _Disk({PATH: "one\ntwo\n"})
        await _join(disk, "ann", "ea", autosave=True)
        await _push("ann", "ea", 0, 0, "zero\n", 8)
        disk.files[PATH] = b"one\ntwo\nthree\n"
        await asyncio.sleep(0.4)
        assert disk.files[PATH] == b"zero\none\ntwo\nthree\n"
    asyncio.run(go())


def test_a_terminals_write_just_before_the_last_editor_leaves_is_kept():
    async def go():
        disk = _Disk({PATH: "one\ntwo\n"})
        await _join(disk, "ann", "ea", autosave=False)
        await _push("ann", "ea", 0, 0, "zero\n", 8)
        disk.files[PATH] = b"one\ntwo\nthree\n"
        await LV.leave("acct", PATH, user="ann", client_id="ea")
        assert disk.files[PATH] == b"zero\none\ntwo\nthree\n"
    asyncio.run(go())


@pytest.mark.parametrize("wrote,ends", [
    (b"zero\none\ntwo\nthree\n", "zero\none\ntwo\nthree\n"),     # it read what was saved meanwhile
    (b"one\ntwo\nthree\n", "zero\none\ntwo\nthree\n"),            # it wrote what it had read before
])
def test_a_save_while_a_tool_runs_is_counted_once(wrote, ends):
    async def go():
        disk = _Disk({PATH: "one\ntwo\n"})
        await _join(disk, "ann", "ea", autosave=False)
        turn = LV.AgentTurn("acct", "chat", "Code chat")
        await turn.__aenter__()
        await _push("ann", "ea", 0, 0, "zero\n", 8)
        await LV.save("acct", PATH, user="ann", client_id="ea")
        disk.files[PATH] = wrote
        await turn.finish([PATH])
        assert LV.doc_for("acct", PATH).text == ends
        assert disk.files[PATH].decode() == ends
    asyncio.run(go())


def test_dont_save_while_a_tool_runs_is_still_dont_save():
    async def go():
        disk = _Disk({PATH: "one\n"})
        await _join(disk, "ann", "ea", autosave=False)
        turn = LV.AgentTurn("acct", "chat", "Code chat")
        await turn.__aenter__()
        await _push("ann", "ea", 0, 0, "zero\n", 4)
        await LV.leave("acct", PATH, user="ann", client_id="ea", save=False)
        disk.files[PATH] = b"one\ntwo\n"
        await turn.finish([PATH])
        assert disk.files[PATH] == b"one\ntwo\n"
    asyncio.run(go())


def test_two_windows_opening_at_once_get_the_same_kept_text():
    async def go():
        disk = _Disk({PATH: "one\n"})
        await _join(disk, "ann", "ea", autosave=False)
        await _push("ann", "ea", 0, 0, "zero\n", 4)
        await asyncio.to_thread(LV._keep_now, LV.doc_for("acct", PATH))
        _restart()
        a, b = await asyncio.gather(_join(disk, "ann", "eb", autosave=False), _join(disk, "ann", "ec", autosave=False))
        assert a["text"] == b["text"] == "zero\none\n"
    asyncio.run(go())


def test_a_page_that_reloads_while_its_last_tab_leaves_is_in_the_file():
    class Slow(_Disk):
        async def write(self, *a, **k):
            await asyncio.sleep(0.1)
            return await super().write(*a, **k)

    async def go():
        disk = Slow({PATH: "one\n"})
        await _join(disk, "ann", "ea", autosave=False)
        await _push("ann", "ea", 0, 0, "zero\n", 4)
        going = asyncio.create_task(LV.leave("acct", PATH, user="ann", client_id="ea"))
        await asyncio.sleep(0.02)
        got = await _join(disk, "ann", "eb", autosave=False)
        await going
        assert got["text"] == "zero\none\n"
        await _push("ann", "eb", got["version"], 0, "more\n", 9)
    asyncio.run(go())


def _asleep(who):
    for p in LV.doc_for("acct", PATH).peers.values():
        if p.who == who:
            p.seen -= LV.PEER_GONE_S + 1


@pytest.mark.parametrize("closes", [{"save": False}, {"save": False, "viewer": True}])
def test_closing_a_file_does_not_throw_away_what_somebody_else_has_not_saved(closes):
    async def go():
        disk = _Disk({PATH: "one\n"})
        await _join(disk, "ann", "ea", autosave=False)
        await _join(disk, "cal", "ec", autosave=False)
        await _push("ann", "ea", 0, 0, "zero\n", 4)
        _asleep("ann")                                              # her laptop slept
        await LV.leave("acct", PATH, user="cal", client_id="ec", **closes)
        assert disk.files[PATH] == b"one\n"
        back = await _join(disk, "ann", "eb", autosave=False)
        assert back["text"] == "zero\none\n" and back["unsaved"]
        # Her own Don't save lets it go, and it does not come back.
        await LV.leave("acct", PATH, user="ann", client_id="eb", save=False)
        assert (await _join(disk, "ann", "ef", autosave=False))["text"] == "one\n"
    asyncio.run(go())


def test_a_viewer_opening_the_file_saves_nothing_and_drops_nothing():
    async def go():
        disk = _Disk({PATH: "one\n"})
        await _join(disk, "ann", "ea", autosave=False)
        await _push("ann", "ea", 0, 0, "zero\n", 4)
        await asyncio.to_thread(LV._keep_now, LV.doc_for("acct", PATH))
        _restart()
        await _join(disk, "vic", "ev", autosave=False)
        await LV.leave("acct", PATH, user="vic", client_id="ev", save=False, viewer=True)
        assert (await _join(disk, "ann", "eb", autosave=False))["text"] == "zero\none\n"
    asyncio.run(go())


@pytest.mark.parametrize("autosave", [True, False])
def test_the_last_editors_text_is_in_the_file_while_a_viewer_reads_on(autosave):
    async def go():
        disk = _Disk({PATH: "one\n"})
        await _join(disk, "ann", "ea", autosave=autosave)
        await _join(disk, "vic", "ev", autosave=True, viewer=True)
        await _push("ann", "ea", 0, 0, "zero\n", 4)
        await LV.leave("acct", PATH, user="ann", client_id="ea")
        assert disk.files[PATH] == b"zero\none\n"
        got = await LV.pull("acct", PATH, user="vic", client_id="ev", version=0)
        assert got["version"] == 1 and not got["unsaved"]
    asyncio.run(go())


@pytest.mark.parametrize("last,ends", [(True, b"zero\none\n"), (False, b"one\n")])
def test_what_autosave_would_have_written_is_written_when_it_leaves(monkeypatch, last, ends):
    monkeypatch.setattr(LV, "FLUSH_DELAY_S", 60)

    async def go():
        disk = _Disk({PATH: "one\n"})
        await _join(disk, "ann", "ea", autosave=True)
        await _join(disk, "cal", "ec", autosave=not last)     # cal saves by hand, or autosaves too
        await _push("ann", "ea", 0, 0, "zero\n", 4)
        await LV.leave("acct", PATH, user="ann", client_id="ea")
        assert disk.files[PATH] == ends
    asyncio.run(go())


def test_dont_save_writes_nothing_while_a_viewer_reads_on():
    async def go():
        disk = _Disk({PATH: "one\n"})
        await _join(disk, "ann", "ea", autosave=False)
        await _join(disk, "vic", "ev", viewer=True)
        await _push("ann", "ea", 0, 0, "zero\n", 4)
        await LV.leave("acct", PATH, user="ann", client_id="ea", save=False)
        assert disk.files[PATH] == b"one\n"
    asyncio.run(go())


def test_a_viewers_window_is_never_what_saves_a_file():
    import inspect
    import routes.code_routes as RR
    src = inspect.getsource(RR)
    join = src[src.index("async def code_live_join"):src.index("async def code_live_kept")]
    leave = src[src.index("async def code_live_leave"):src.index("async def code_live_leave") + 900]
    assert 'viewer=place.role == "viewer"' in join
    assert 'viewer=place.role == "viewer"' in leave


# ── big files ────────────────────────────────────────────────────────────────

def _lines(rng, n):
    return "".join(rng.choice(["},\n", "\n", "  {\n", f"  {rng.randrange(40)}: {rng.randrange(9)},\n"]) for _ in range(n))


def test_a_comparison_is_right_whatever_the_size():
    rng = random.Random(7)
    for n in (0, 1, 5, 60, 900, 3000):
        a = _lines(rng, n)
        lines = a.splitlines(keepends=True)
        for _ in range(max(1, n // 40)):
            at = rng.randrange(len(lines) + 1)
            lines[at:at + rng.randrange(3)] = [_lines(rng, rng.randrange(3))]
        b = "".join(lines)
        assert LV.apply_edits(a, LV.diff(a, b)) == b
    assert LV.apply_edits("x" * 9 + "\n" * 5000, LV.diff("x" * 9 + "\n" * 5000, "")) == ""


@pytest.mark.parametrize("a,b", [
    ("\n" * 40_000, "x\n" + "\n" * 39_000 + "y\n" + "\n" * 1000),
    ("".join(f"{n}\n" for n in range(40_000)), "".join(f"{n}\n" if n % 2 else f"  {n}\n" for n in range(40_000))),
    ("a," * 9_000 + "\n", "a;" * 9_000 + "\n"),
])
def test_a_big_file_with_alike_lines_is_compared_quickly(a, b):
    started = time.process_time()
    assert LV.apply_edits(a, LV.diff(a, b)) == b
    assert time.process_time() - started < 6


def _nest(n):
    a = [f"{x}\n" for k in range(n) for x in (k + 1, k)]
    return "".join(a), "".join(x for k in range(0, len(a), 2) for x in (a[k + 1], a[k]))


@pytest.mark.parametrize("a,b", [
    ("\n}\n" * 995, "}\n\n\n" * 663),                                   # 4 KB of blank lines and braces
    (_lines(random.Random(1), 1900), _lines(random.Random(2), 1900)),
    _nest(20_000),
    ("".join(f"k{n}\n" + "a, " * 900 + "\n" for n in range(50)), "".join(f"k{n}\n" + "a; b " * 600 + "\n" for n in range(50))),
])
def test_no_two_texts_take_long_to_compare(a, b):
    started = time.process_time()
    assert LV.apply_edits(a, LV.diff(a, b)) == b
    assert time.process_time() - started < 2


def test_many_changes_on_both_sides_merge_quickly():
    lines = [f"{n} foo bar\n" for n in range(30_000)]
    ours = "".join(x.replace("foo", "baz") if n % 2 else x for n, x in enumerate(lines))
    theirs = "".join(x.replace("bar", "qux") if n % 2 else x for n, x in enumerate(lines))
    started = time.process_time()
    got = LV.apply_edits(ours, LV.merge3("".join(lines), ours, theirs))
    assert time.process_time() - started < 5
    assert got.count("foo bar") == 15_000 and "29999 baz" in got and "29999 baz bar" not in got


def test_a_small_change_in_alike_lines_stays_small():
    a = _lines(random.Random(4), 1500).splitlines(keepends=True)
    b = a[:]
    b[100] = "Q\n"
    del b[1200]
    edits = LV.diff("".join(a), "".join(b))
    assert LV.apply_edits("".join(a), edits) == "".join(b)
    assert sum(t - f + len(ins) for f, t, ins in edits) < 60


def test_others_go_on_while_a_file_is_compared(monkeypatch):
    """The comparing is done beside the loop, whoever made the change."""
    import threading
    on = []
    real = LV.diff
    monkeypatch.setattr(LV, "diff", lambda a, b: on.append(threading.current_thread() is threading.main_thread()) or real(a, b))

    async def go():
        disk = _Disk({PATH: "one\ntwo\n"})
        await _join(disk, "ann", "ea", autosave=False)
        disk.files[PATH] = b"one\ntwo\nthree\n"
        await LV.check_disk(LV.doc_for("acct", PATH), force=True)
        turn = LV.AgentTurn("acct", "chat", "Code chat")
        await turn.__aenter__()
        await _push("ann", "ea", 1, 0, "zero\n", 14)
        await LV.save("acct", PATH, user="ann", client_id="ea")
        disk.files[PATH] = b"zero\none\ntwo\nfour\n"
        await turn.finish([PATH])
        assert LV.doc_for("acct", PATH).text == "zero\none\ntwo\nfour\n"
    asyncio.run(go())
    assert on and not any(on)


def test_replacing_everywhere_in_a_big_file_is_quick():
    text = "é" + "foo bar\n" * 60_000
    changes = [1] + [p for _ in range(20_000) for p in ([3, "baz"], 5)] + [40_000 * 8]
    started = time.process_time()
    new, edits = LV.apply_json(text, changes)
    assert time.process_time() - started < 3
    assert new == "é" + "baz bar\n" * 20_000 + "foo bar\n" * 40_000 and len(edits) == 20_000
    mixed = "a😀é😀b"
    assert LV.apply_json(mixed, [1, [2, "x"], 1, [2], 1])[0] == "axéb"
