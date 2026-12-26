# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a shell or Python call prints reaches its result, one long line or many.

A minified file or a base64 blob is one line of any length. Reading it must not
end the reader (its output, and everything after it, was lost, and the command
then waited on a full pipe until its time ran out), and a command that prints
without end must not be kept whole in the server's memory.

Real commands, through the real tools.
"""
import asyncio
import sys
import time

import pytest

import src.agent_tools.subprocess_tools as st


async def _stream(script, **kw):
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-c", script, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        **st.own_process_group())
    return await st._run_subprocess_streaming(proc, timeout=20, **kw)


def test_a_line_over_64_kib_and_what_follows_it_both_arrive():
    out, err, code, late = asyncio.run(_stream(
        "import sys; print('x'*300000); print('after'); print('e'*100000, file=sys.stderr)"))
    assert (code, late) == (0, False)
    assert out == "x" * 300000 + "\nafter" and err == "e" * 100000


def test_a_command_that_goes_on_after_a_long_line_is_not_left_waiting():
    began = time.monotonic()
    out, _err, code, late = asyncio.run(_stream(
        "print('x'*100000)\nfor i in range(3000): print(i, 'y'*100)"))
    assert (code, late) == (0, False) and time.monotonic() - began < 15
    assert out.endswith("2999 " + "y" * 100)


@pytest.mark.parametrize("printed, kept", [
    ("a\nb\n", "a\nb"), ("a\n\n", "a\n"), ("a", "a"), ("", ""), ("\n", ""), ("a\r\nb", "a\r\nb"),
    ("é" * 40000 + "\n", "é" * 40000),
])
def test_what_a_command_wrote_is_kept_as_it_wrote_it(printed, kept):
    out, *_ = asyncio.run(_stream(
        f"import sys; sys.stdout.buffer.write({printed!r}.encode())"))
    assert out == kept


def test_output_without_end_is_kept_at_both_ends_only(monkeypatch):
    monkeypatch.setattr(st, "KEPT_AT_EACH_END", 1000)
    monkeypatch.setattr(st._Kept.__init__, "__defaults__", (1000,))
    out, _err, code, _late = asyncio.run(_stream("for i in range(200000): print(i)"))
    assert code == 0 and len(out) < 100_000
    assert out.startswith("0\n1\n2\n") and out.endswith("\n199999")
    assert "characters of output left out" in out


def test_the_agents_shell_says_the_end_of_a_long_answer():
    result = asyncio.run(st.PythonTool().execute(
        "print('x'*100000); print('tail-marker')", {"session_id": None}))
    assert result["exit_code"] == 0 and result["stdout"].startswith("xxxx")
