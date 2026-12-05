# SPDX-License-Identifier: AGPL-3.0-or-later
"""Apollo's board says what the goal's model is doing, from the run's events.

The owner's test on Cybertooth (2026-12-04): qwen3.8-27b spent about two and a
half minutes reading its prompt and GLM 4.6v Flash stopped at 170 tokens, and
the board said "Thinking…" through both. He asked to see what is going on at
all times without asking a model for its status.

The run reports its phase (`apollo.watch`, through `GET /tasks/{id}/run`):
reading the prompt and its size, writing and how much, or a tool. Under node,
the words for each, then the board drawing them in *On it now*.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_tool_effect_surfaces_js import _make_sandbox, _run  # noqa: E402
import test_apollos_board_ticks_the_plan_follows_the_run_and_stops_js as board_js  # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")


@pytest.fixture(scope="module")
def box(tmp_path_factory):
    return _make_sandbox(tmp_path_factory.mktemp("apollophase"), board_js.DECK, board_js._SHIM, board_js._STUBS)


def test_each_phase_reads_in_plain_words(box):
    o = _run(box, board_js._MODEL, """
        out({
          reading: M.phaseWords({ kind: 'reading', seconds: 150, prompt_tokens: 5700 }),
          early: M.phaseWords({ kind: 'reading', seconds: 4, prompt_tokens: 0 }),
          writing: M.phaseWords({ kind: 'writing', tokens: 170, quiet_seconds: 2 }),
          quiet: M.phaseWords({ kind: 'writing', tokens: 170, quiet_seconds: 95 }),
          thinking: M.phaseWords({ kind: 'writing', tokens: 1, thinking: true }),
          tool: M.phaseWords({ kind: 'tool', tool: 'bash', seconds: 12 }),
          between: M.phaseWords({ kind: 'between' }),
          none: M.phaseWords(null),
          stopped: M.liveNow({ ...LIVE, status: 'none', phase: { kind: 'reading', seconds: 1 } }).phase,
        });
    """)
    assert o["reading"] == "Reading the prompt (about 5.7k tokens), 3 min so far"
    assert o["early"] == "Reading the prompt, 4 s so far"
    assert o["writing"] == "Writing: 170 tokens"
    assert o["quiet"] == "Writing: 170 tokens, nothing new for 2 min"
    assert o["thinking"] == "Thinking: 1 token"
    assert o["tool"] == "Running bash, 12 s so far"
    assert o["between"] == "Getting the next step ready"
    assert o["none"] == "" and o["stopped"] == "", "a run that is not going has no phase"


def test_the_board_shows_the_phase_in_place_of_thinking(box):
    o = _run(box, board_js._PREAMBLE, """
        server.tasks = [GOAL]; server.team = SOLO;
        server.live = { g1: { ...LIVE, saying: '', thinking: true, steps: [],
                              phase: { kind: 'reading', seconds: 150, prompt_tokens: 5700, tokens: 0, round: 1 } } };
        D.mountDeck();
        await D.openGoal('g1');
        await settle();
        const now = section('On it now');
        const o = { phase: texts(now, '.apo-live-phase'), say: texts(now, '.apo-live-say') };
        D.unmountDeck();
        out(o);
    """)
    assert o["phase"] == ["Reading the prompt (about 5.7k tokens), 3 min so far."]
    assert o["say"] == [], "no Thinking… under a phase that says what the model is doing"
