# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2940`: a call whose arguments can't be read is handed back, not dropped.

One slip in a model's JSON (cut off part way, quoted like Python, a comma too
many, the path left out) made no tool block, and nothing said so: the turn ended
as *"The model returned an empty response. Please try again or switch to a
different model."*, or as a blank reply when the model had reasoned first, or as
silence after an earlier call. A name that doesn't exist was already handed back
(`B1383`); this is the same road for a call that is only written wrong.

Driven through the real `stream_agent_loop` with a scripted model. What must
never change is asserted throughout: a call that couldn't be read never runs,
not even the part of it that arrived.
"""
import asyncio
import json

import pytest

import src.agent_loop as agent_loop
from src.tool_parsing import parse_tool_blocks, unread_call_in_text
from src.tool_schemas import function_call_to_tool_block, unread_call_reason

GOOD = {"name": "bash", "arguments": '{"command": "echo hi"}'}
# Reading asks nobody, so a turn can make several.
READ = {"name": "read_file", "arguments": '{"path": "a.txt"}'}

BAD = {
    "cut off in a string": ("bash", '{"command": "rm -rf /tmp/build', "cut off"),
    "cut off between fields": ("write_file", '{"path": "a.txt", "content": "x"', "cut off"),
    "python quotes": ("bash", "{'command': 'ls'}", "not valid JSON"),
    "a comma too many": ("bash", '{"command": "ls",}', "not valid JSON"),
    "raw quotes inside": ("bash", '{"command": "echo "hi""}', "not valid JSON"),
    "the path left out": ("read_file", "{}", "`path`"),
    "a list for a mailbox": ("list_emails", '["INBOX"]', "not a JSON object"),
}


def _drive(monkeypatch, script, *, native=True, max_rounds=8):
    """One entry per round: a list of native calls, a string of prose, or a
    `(reasoning, calls)` pair."""
    ran, requests = [], []
    rounds = iter(script)
    monkeypatch.setattr(agent_loop, "get_setting", lambda key, default=None: default)
    monkeypatch.setattr(agent_loop, "get_mcp_manager", lambda: None)
    monkeypatch.setattr(agent_loop, "estimate_tokens", lambda *a, **k: 10)
    monkeypatch.setattr(agent_loop, "blocked_tools_for_owner", lambda owner: set())
    monkeypatch.setattr(agent_loop, "_agent_route_tool_mode",
                        lambda *a, **k: (native, False, False))

    async def fake_stream(candidates, messages, **kwargs):
        requests.append([dict(m) for m in messages])
        step = next(rounds, "All done.")
        if isinstance(step, tuple):
            yield "data: " + json.dumps({"delta": step[0], "thinking": True}) + "\n\n"
            step = step[1]
        if isinstance(step, list):
            yield f'data: {json.dumps({"type": "tool_calls", "calls": step})}\n\n'
        else:
            yield "data: " + json.dumps({"delta": step}) + "\n\n"
        yield "data: [DONE]\n\n"

    async def fake_execute(block, *args, **kwargs):
        ran.append((block.tool_type, block.content))
        return block.tool_type, {"output": "ok", "exit_code": 0}

    monkeypatch.setattr(agent_loop, "stream_llm_with_fallback", fake_stream)
    monkeypatch.setattr(agent_loop, "execute_tool_block", fake_execute)

    async def _drain():
        return [c async for c in agent_loop.stream_agent_loop(
            "http://127.0.0.1:9/v1", "small-local-model",
            [{"role": "user", "content": "list the folder in the shell"}],
            max_rounds=max_rounds, relevant_tools={"bash", "read_file", "write_file", "list_emails"},
            owner="local", _is_teacher_run=True)]

    events = []
    for chunk in asyncio.run(_drain()):
        if chunk.startswith("data: {"):
            events.append(json.loads(chunk[6:]))
    return events, ran, requests


def _reply(events):
    return "".join(e.get("delta", "") for e in events if "delta" in e and not e.get("thinking"))


def _told(messages):
    return "\n".join(str(m.get("content") or "") for m in messages[-2:])


@pytest.mark.parametrize("name,args,why", BAD.values(), ids=BAD.keys())
def test_the_model_is_told_what_was_wrong_and_goes_on(monkeypatch, name, args, why):
    events, ran, requests = _drive(
        monkeypatch, [[{"name": name, "arguments": args}], [GOOD], "The folder is empty."])
    assert ran == [("bash", "echo hi")], "the unreadable call ran, or the good one didn't"
    told = _told(requests[1])
    assert f"`{name}`" in told and why in told
    reply = _reply(events)
    assert "empty response" not in reply and reply.strip().endswith("The folder is empty.")
    row = [e for e in events if e.get("policy") == "unread_call"]
    assert [e["tool"] for e in row] == [name] and "nothing ran" in row[0]["reason"]


def test_the_broken_call_is_not_put_in_the_next_request(monkeypatch):
    """Providers refuse a request whose history holds arguments that don't parse."""
    _events, _ran, requests = _drive(
        monkeypatch, [[{"name": "bash", "arguments": '{"command": "rm -rf /tmp/build'}], "Done."])
    assert "rm -rf /tmp/build" not in json.dumps(requests[1])


def test_after_reasoning_alone_the_reply_is_never_blank(monkeypatch):
    bad = ("I should list it.", [{"name": "bash", "arguments": "{'command': 'ls'}"}])
    events, ran, requests = _drive(monkeypatch, [bad] * 8)
    assert not ran
    assert len(requests) == 1 + agent_loop._MAX_UNKNOWN_TOOL_NUDGES
    assert "could not be read" in _reply(events) and "'bash'" in _reply(events)
    # And a goal's lead that ended so did not deliver a report.
    from src.apollo.runs import model_gave_nothing
    assert model_gave_nothing(_reply(events)).startswith("Its model kept making a tool call that could not be read ('bash'")


def test_after_an_earlier_call_the_turn_goes_on(monkeypatch):
    events, ran, _ = _drive(monkeypatch, [
        [READ], [{"name": "bash", "arguments": '{"command": "l'}], [READ], "Finished."])
    assert len(ran) == 2 and _reply(events).strip().endswith("Finished.")


def test_slips_far_apart_do_not_add_up(monkeypatch):
    bad = [{"name": "bash", "arguments": '{"command": "l'}]
    script = []
    for n in range(4):
        script += [bad, [{"name": "read_file", "arguments": json.dumps({"path": f"{n}.txt"})}]]
    events, ran, _ = _drive(monkeypatch, script + ["Finished."], max_rounds=12)
    assert len(ran) == 4 and _reply(events).strip().endswith("Finished.")


def test_a_good_call_beside_a_broken_one_runs_and_the_model_hears_of_both(monkeypatch):
    _events, ran, requests = _drive(
        monkeypatch, [[GOOD, {"name": "read_file", "arguments": "{}"}], "Done."])
    assert ran == [("bash", "echo hi")]
    assert "`read_file`" in _told(requests[1]) and "`path`" in _told(requests[1])


@pytest.mark.parametrize("text", [
    '<tool_call>{"name":"bash","arguments":{"command":"ls",}}</tool_call>',
    '<tool_call>{"name":"bash","arguments":{"command":"ls -la',
    '<invoke name="bash"><parameter name="command">ls',
    '<function=bash>{"command":"ls",}</function>',
    'Let me look.\n<tool_call>\n{"name": "bash", "arguments": {"command": "ls"',
    '[TOOL_CALLS]bash{"command": "ls",}',
    '[TOOL_CALLS] [{"name": "bash", "arguments": {"command": "ls",}}]',
    '<think>I should list it.</think>\n<tool_call>{"name":"bash",}</tool_call>',
    'I will list it.\n<tool_call>',
])
def test_a_call_written_in_the_text_is_handed_back_too(monkeypatch, text):
    assert parse_tool_blocks(text) == [] and unread_call_in_text(text)
    events, ran, requests = _drive(monkeypatch, [text, "The folder is empty."], native=False)
    assert not ran and len(requests) == 2
    assert "could not be read" in _told(requests[1])
    assert "empty response" not in _reply(events)


@pytest.mark.parametrize("text", [
    "",
    "Nothing to do.",
    "Models write calls as `<tool_call>{...}</tool_call>`.",
    "Like this:\n```\n<tool_call>{\"name\":\"x\",}\n```",
    "The markup <tool_call>{…}</tool_call> wraps a call, and the server parses it.",
    "To call a tool, a Hermes model wraps its JSON in <tool_call> tags. That is the whole format.",
    "Use the [TOOL_CALLS] token in Mistral templates; it is token id 9.",
    "The WCF proxy calls <invoke method='x'/> and returns.",
    "Hermes models emit <tool_call>{...}</tool_call>",
    "Models end a turn with <tool_call>",
    "~~~\n<tool_call>{\"name\":\"x\",}\n~~~\nDone.",
    "Indented:\n\n    <tool_call>{\"name\":\"x\",}\n",
    "<think>I might use <tool_call>{\"name\": but I know it.</think>The folder holds two files.",
    "It starts <tool_call>{\"name\": \"x\"\n\nand the server waits for the rest.",
])
def test_words_about_a_call_are_not_a_call(text):
    assert not unread_call_in_text(text)


def test_an_answer_about_markup_is_said_once(monkeypatch):
    answer = "A Hermes model wraps its JSON in <tool_call> tags. That is the whole format."
    _events, _ran, requests = _drive(monkeypatch, [answer] * 5)
    assert len(requests) == 1


def test_the_reason_and_the_refusal_never_differ():
    for name, args, _why in BAD.values():
        assert function_call_to_tool_block(name, args) is None and unread_call_reason(name, args)
    for name, args in (("bash", '{"command": "ls"}'), ("bash", ""), ("read_file", '{"path": "a"}')):
        assert function_call_to_tool_block(name, args) and not unread_call_reason(name, args)
    assert unread_call_reason("no_such_tool", "{'a'") == ""


def test_a_deep_or_huge_argument_is_refused_not_a_crash():
    for args in ("[" * 200_000, '{"command": ' + "9" * 5000 + "}"):
        function_call_to_tool_block("bash", args)
        unread_call_reason("bash", args)

