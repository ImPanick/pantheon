# SPDX-License-Identifier: AGPL-3.0-or-later
"""A local response can stall or make progress entirely inside a single round."""
import pytest

from src.agent_stops import GenerationWatch


_ACTION = "I'll call the catalog tool.\nitem: sample-32\noperation: count\n"


@pytest.mark.parametrize("thinking", [True, False])
@pytest.mark.parametrize("stride", [1, 5, 31, 120, 16000])
def test_detects_repeated_action_regardless_of_provider_frames(thinking, stride):
    text = "".join(_ACTION.replace("I'll", "I will" if i % 2 else "I'll") for i in range(30))
    watch = GenerationWatch("Find duplicate entries in my catalog.")
    for i in range(0, len(text), stride):
        if watch.repeated(text[i:i+stride], thinking):
            assert i < len(_ACTION) * 10
            return
    pytest.fail("The model has still not made a call")


def test_an_alternating_introduction_does_not_hide_the_same_request():
    watch = GenerationWatch("Count these items.")
    assert watch.repeated(("Let me check these sample items. " + _ACTION) * 18, True)


@pytest.mark.parametrize("thinking", [True, False])
def test_changing_values_and_long_useful_streams_keep_going(thinking):
    watch = GenerationWatch("Check each entry in the catalog.")
    for i in range(1024):
        assert not watch.repeated(_ACTION.replace("sample-32", f"sample-{i}"), thinking)
        assert len(watch._tail) <= 8192


def test_requested_quotation_is_not_an_action_and_channel_change_starts_a_new_cycle():
    assert not GenerationWatch("Repeat this sentence 20 times.").repeated(_ACTION * 20, False)
    watch = GenerationWatch("Check the catalog.")
    assert not watch.repeated(_ACTION * 6, True)
    assert not watch.repeated(_ACTION * 6, False)
    assert not watch.repeated("A useful result was found. " * 500, True)


def test_intermediate_results_break_the_cycle():
    watch = GenerationWatch("Count all items.")
    for i in range(20):
        assert not watch.repeated(_ACTION * 4 + f"Measured count {i}.\n", False)


def test_repeat_the_check_is_an_action_and_not_a_request_to_quote_text():
    assert GenerationWatch("Repeat the check once.").repeated(_ACTION * 10, False)


@pytest.mark.asyncio
@pytest.mark.parametrize("thinking", [True, False])
async def test_continuous_action_stops_the_actual_provider_once(monkeypatch, thinking):
    import json
    from src import agent_loop as loop

    monkeypatch.setenv("PANTHEON_FIRST_PARTY_SKILLS", "")
    monkeypatch.setattr(loop, "get_mcp_manager", lambda: None)
    monkeypatch.setattr(loop, "get_setting", lambda key, default=None: default)
    monkeypatch.setattr(loop, "blocked_tools_for_owner", lambda owner: set())
    monkeypatch.setattr(loop, "estimate_tokens", lambda *a, **kw: 20)
    attempts, closed, forwarded = [], [], []

    async def generate(*args, **kwargs):
        attempts.append(1)
        try:
            for i in range(500):
                forwarded.append(i)
                yield "data: " + json.dumps({"delta": _ACTION, "thinking": thinking}) + "\n\n"
        finally:
            closed.append(1)

    async def never_dispatch(*args, **kwargs):
        pytest.fail("An unfinished proposal is not a tool request")

    monkeypatch.setattr(loop, "stream_llm_with_fallback", generate)
    monkeypatch.setattr(loop, "execute_tool_block", never_dispatch)
    chunks = [chunk async for chunk in loop.stream_agent_loop(
        "http://127.0.0.1/v1", "synthetic-local",
        [{"role": "user", "content": "Count the catalog entries"}],
        relevant_tools={"update_plan"})]
    events = [json.loads(chunk[6:]) for chunk in chunks if chunk.startswith("data: {")]
    assert attempts == closed == [1] and len(forwarded) <= 10
    terminal, = [e["data"] for e in events if e.get("type") == "agent_terminal"]
    assert terminal["failed"] and terminal["failure"]["code"] == "repeated_generation"
    assert not any(e.get("type") in {"tool_start", "metrics"} for e in events)
    assert not any("[DONE]" in chunk for chunk in chunks)
    assert "thinking" not in terminal
    error, = [json.loads(chunk.split("data: ", 1)[1]) for chunk in chunks if chunk.startswith("event: error")]
    assert error["fallback_eligible"] is False


@pytest.mark.parametrize("stride", [1, 32, 4096])
def test_same_multiline_proposal_with_non_english_narration(stride):
    unit = "Voy a consultar el contador.\nitem: blue-19\nsteps:\n  - operation: count\n"
    watch = GenerationWatch("Consulta este catálogo.")
    text = unit * 32
    assert any(watch.repeated(text[i:i + stride], True) for i in range(0, len(text), stride))
    watch = GenerationWatch("Consulta este catálogo.")
    for i in range(1000):
        assert not watch.repeated(unit.replace("blue-19", f"blue-{i}"), True)


@pytest.mark.asyncio
async def test_a_quoted_object_on_the_provider_wire_is_still_refused(monkeypatch):
    import json
    from src import agent_runs, llm_core
    from src.agent_stops import ProviderStreamStop
    from test_llm_core_streaming import _FakeClient

    run = agent_runs._Run()
    run.steerable = True
    monkeypatch.setattr(agent_runs, "draining_run", lambda sid: run)
    wrapped = json.dumps(json.dumps({"plan": "- [ ] check the sample notes"}))
    delta = {"tool_calls": [{"index": 0, "type": "function",
                             "function": {"name": "update_plan", "arguments": wrapped}}]}
    lines = ["data: " + json.dumps({"choices": [{"delta": delta}]}), "data: [DONE]"]
    monkeypatch.setattr(llm_core, "_client_for", lambda url: _FakeClient(lines))
    chunks = [part async for part in llm_core._stream_llm_inner(
        "http://127.0.0.1:8101/v1", "synthetic-local",
        [{"role": "user", "content": "Plan a review."}], session_id="sample")]
    assert isinstance(chunks[-1], ProviderStreamStop)
    assert chunks[-1].reason == "invalid_tool_proposal"
    assert not any("update_plan" in part for part in chunks)
