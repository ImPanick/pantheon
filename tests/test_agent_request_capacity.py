# SPDX-License-Identifier: AGPL-3.0-or-later
"""Inspect the actual candidate leaving the route builder. All providers are scripted."""
import json
from types import SimpleNamespace

import pytest

from src import agent_loop as loop, llm_core, model_context
from src.tool_policy import ToolPolicy
from tests.helpers.apollo_db import apollo_db  # noqa: F401
from tests.test_scheduler_prompt_cache_time import _make_task, _patch_scheduler_deps

LOCAL = "http://127.0.0.1:17929/v1"
PLAN = "https://chatgpt.com/backend-api/codex"
TASK = "Summarize the sample log from the notes. Keep the original ordering."
MODEL = "fixture-window-12b"


@pytest.fixture
def wire(monkeypatch):
    state = SimpleNamespace(window=32768, native=True, requests=[], told=[], summaries=[])

    async def capture(url, model, messages, **kwargs):
        state.requests.append((url, model, llm_core._sanitize_llm_messages(messages),
                               kwargs.get("tools") or []))
        yield 'data: {"delta": "Synthetic answer."}\n\n'
        yield "data: [DONE]\n\n"

    async def summarize(*args, **kwargs):
        state.summaries.append((args, kwargs))
        return "Synthetic summary."

    monkeypatch.setattr(llm_core, "stream_llm", capture)
    monkeypatch.setattr(loop, "get_setting", lambda key, default=None: default)
    monkeypatch.setattr(loop, "get_mcp_manager", lambda: None)
    monkeypatch.setattr(loop, "blocked_tools_for_owner", lambda owner: set())
    monkeypatch.setattr(loop, "_endpoint_declared_supports", lambda *a: state.native)
    monkeypatch.setattr(model_context, "_context_cache", {})
    monkeypatch.setattr(model_context, "_query_context_length", lambda *a: (
        state.window or model_context.DEFAULT_CONTEXT, bool(state.window),
        model_context.BASIS_REPORTED if state.window else model_context.BASIS_FALLBACK))
    monkeypatch.setattr("src.context_compactor.resolve_endpoint", lambda *a, **k: (None, None, None))
    monkeypatch.setattr("src.context_compactor.llm_call_async", summarize)
    return state


async def ask(wire, *, task=TASK, system="Keep this request private.", url=LOCAL,
              model=MODEL, tools=("manage_notes",), **kwargs):
    messages = [{"role": "system", "content": system}, {"role": "user", "content": task}]
    return [chunk async for chunk in loop.stream_agent_loop(
        url, model, messages, owner="local", max_rounds=3, relevant_tools=set(tools),
        tool_policy=ToolPolicy(allowed_tools=list(tools)), on_model_call=lambda *a: wire.told.append(a),
        **kwargs)]


def failures(events):
    return [json.loads(e[6:])["data"]["failure"] for e in events
            if e.startswith("data: {") and json.loads(e[6:]).get("type") == "agent_terminal"]


def test_a_written_result_cannot_lose_its_guard_even_if_the_last_call_was_native():
    from src.context_compactor import trim_for_context
    from src.prompt_security import GUARD_OPEN, untrusted_context_message

    earlier = [{"role": "assistant", "content": '```manage_documents\n{"action":"list"}\n```'},
               untrusted_context_message("tool execution results", "LIST " * 4000)]
    loop._mark_in_turn(earlier)
    latest = [{"role": "assistant", "tool_calls": [
        {"id": "two", "type": "function", "function": {"name": "manage_documents",
                                                       "arguments": '{"action":"list_folders"}'}}]},
              {"role": "tool", "tool_call_id": "two", "content": "Two folders"}]
    source = [{"role": "user", "content": TASK}, *earlier, *latest]
    fit = trim_for_context(source, 6000, reserve_tokens=1024)
    assert fit[2]["content"].startswith("[An earlier tool result")
    checks = dict(window=8192, source=source, assignment=TASK, steers=[], scope=[])
    # A normal long turn may omit a result already read. An approval cannot.
    loop._check_agent_request(fit, [], **checks)
    with pytest.raises(loop.RequestCapacityError):
        loop._check_agent_request(fit, [], resumed_pairs=loop._fenced_pairs(source), **checks)

    # Reproduce the incomplete wrapper seen on the wire, even if a future
    # trimmer learns to keep the whole header on a narrow request.
    broken = [earlier[0], dict(earlier[1], content=earlier[1]["content"].split(GUARD_OPEN, 1)[1][:300])]
    with pytest.raises(loop.RequestCapacityError):
        loop._check_agent_request([source[0], *broken, *latest], [], **checks)


def test_brief_written_calls_keep_arguments_and_operator_sections(monkeypatch):
    from tests.helpers.tool_suite_probe import prompt_tool_names

    custom = "- ```manage_settings``` — Only list the preferences for this project."
    monkeypatch.setattr(loop, "get_builtin_overrides", lambda: {"manage_settings": custom})
    tools = set(loop._BRIEF_FENCED_GUIDANCE) | {"list_sessions", "manage_memory"}
    prompt = loop._assemble_prompt(tools, {"manage_memory"}, brief=True)
    assert custom in prompt and "manage_memory" not in prompt_tool_names(prompt)
    assert tools - {"manage_memory"} <= prompt_tool_names(prompt)
    for schema in loop.FUNCTION_TOOL_SCHEMAS:
        fn = schema["function"]
        if fn["name"] not in tools - {"manage_memory", "manage_settings", "list_sessions"}:
            continue
        line = next(s for s in prompt.splitlines() if s.startswith(f"- ```{fn['name']}```"))
        for key, prop in fn["parameters"]["properties"].items():
            assert key in line and all(value in line for value in prop.get("enum", ()))


@pytest.mark.asyncio
@pytest.mark.parametrize("url,model", [(PLAN, "gpt-5"), (LOCAL, "pantheon-qwen3-lab")])
async def test_text_only_adapter_advertises_a_usable_written_call(wire, url, model):
    await ask(wire, url=url, model=model)
    [(selected, used, messages, tools)] = wire.requests
    assert (selected, used) == (url, model)
    if url == PLAN:
        payload = llm_core._build_chatgpt_responses_payload(used, messages, 0.3, 2048, stream=True)
        assert "tools" not in payload and TASK in json.dumps(payload["input"])
        system = payload["instructions"]
    else:
        system = messages[0]["content"]
    assert tools == []
    assert "```manage_notes" in system
    assert loop._COMPACT_PREAMBLE not in system


@pytest.mark.asyncio
async def test_plan_does_not_also_order_execution(wire):
    await ask(wire, plan_mode=True, tools=("read_file", "update_plan"))
    [(_, _, messages, tools)] = wire.requests
    system = messages[0]["content"]
    assert loop.PLAN_MODE_DIRECTIVE in system
    assert "BIAS TOWARD ACTION" not in system
    assert {t["function"]["name"] for t in tools} == {"read_file"}


@pytest.mark.asyncio
async def test_no_tool_step_has_no_native_or_action_promise(wire):
    await ask(wire, tools=())
    [(_, _, messages, tools)] = wire.requests
    assert not tools and TASK in messages[-1]["content"]
    assert loop._COMPACT_PREAMBLE not in messages[0]["content"]
    assert "BIAS TOWARD ACTION" not in messages[0]["content"]


@pytest.mark.asyncio
async def test_native_step_still_has_its_tool_and_chosen_model(wire):
    await ask(wire)
    [(url, model, messages, tools)] = wire.requests
    assert (url, model) == (LOCAL, MODEL)
    assert {t["function"]["name"] for t in tools} == {"manage_notes"}
    assert loop._COMPACT_PREAMBLE in messages[0]["content"]
    assert TASK in messages[-1]["content"] and len(wire.told) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("oversize", ["assignment", "persona", "schema"])
async def test_no_attempt_or_silent_fallback_when_required_input_wont_fit(wire, oversize):
    wire.window = 4096
    long = "Only the saved record. " * 950
    task = long + TASK if oversize == "assignment" else TASK
    system = long + "Required role boundary." if oversize == "persona" else "Use the saved item only."
    tools = ("infra", "apollo", "board", "manage_memory", "ask_user", "update_plan",
             "ui_control", "use_skill", "find_tools") if oversize == "schema" else ("read_file",)
    events = await ask(wire, task=task, system=system, tools=tools,
                       fallbacks=[("http://127.0.0.1:17930/v1", "backup", {})])
    assert not wire.requests and not wire.told
    [failure] = failures(events)
    assert failure["code"] == "request_capacity" and failure["status"] == 413
    assert "Required role boundary" not in failure["message"]
    assert any(e.startswith("event: error") and "request_capacity" in e for e in events)
    assert "data: [DONE]\n\n" not in events


@pytest.mark.asyncio
@pytest.mark.parametrize("goal", [False, True])
async def test_scheduler_capacity_failure_prevents_grace_and_simple_success(monkeypatch, goal):
    from src.task_scheduler import TaskScheduler

    _patch_scheduler_deps(monkeypatch)
    extra = []

    async def stops(**kwargs):
        yield 'data: {"type":"agent_terminal","data":{"failed":true,"failure":{"code":"request_capacity","status":413}}}\n\n'

    async def unexpected(*args, **kwargs):
        extra.append(True)
        return "False success"

    monkeypatch.setattr(loop, "stream_agent_loop", stops)
    monkeypatch.setattr("src.task_endpoint.resolve_task_candidates", lambda **kw: [])
    monkeypatch.setattr("src.task_endpoint.task_llm_call_async", unexpected)
    monkeypatch.setattr(TaskScheduler, "_usable_route", lambda self, db, task, url, model: (url, model))
    sched = TaskScheduler(session_manager=None)
    if goal:
        sched._runs()["case"] = {"goal_model": True, "trigger": None}
    with pytest.raises(RuntimeError) as error:
        await sched._execute_llm_task(_make_task(), db=None, run_id="case")
    assert getattr(error.value, "code", "") == "request_capacity"
    assert not extra


@pytest.mark.asyncio
async def test_duplicate_in_history_cannot_replace_current_assignment(wire, monkeypatch):
    from src import context_compactor

    messages = [{"role": "user", "content": "Earlier quotation: " + TASK},
                {"role": "assistant", "content": "Noted."},
                {"role": "user", "content": TASK}]

    def incomplete(before, *args, **kwargs):
        return [m for m in before if m.get("content") != TASK]

    monkeypatch.setattr(context_compactor, "trim_for_context", incomplete)
    events = [e async for e in loop.stream_agent_loop(LOCAL, MODEL, messages, owner="local",
                                                      relevant_tools={"manage_notes"}, max_rounds=3)]
    assert not wire.requests
    assert failures(events)[0]["code"] == "request_capacity"


@pytest.mark.asyncio
async def test_greeting_with_oversize_role_stops_before_dispatch(wire):
    wire.window = 4096
    events = await ask(wire, task="hello", system="Keep this scope. " * 1700)
    assert not wire.requests and not wire.told
    assert failures(events)[0]["code"] == "request_capacity"


@pytest.mark.asyncio
async def test_general_finetune_never_promises_tools_it_cannot_use(wire):
    model = "pantheon-qwen3-general"
    message = "Explain why the moon has phases."
    events = [e async for e in loop.stream_agent_loop(
        LOCAL, model, [{"role": "user", "content": message}], owner="local", max_rounds=3)]
    assert not failures(events)
    [(_, chosen, messages, tools)] = wire.requests
    assert chosen == model and not tools
    assert message in json.dumps(messages)
    assert "mcp__email__" not in messages[0]["content"] and "manage_memory" not in messages[0]["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize("window", [None, 4096, 8192, 32768])
async def test_only_authorized_map_and_complete_identity_reach_the_model(
        wire, window, monkeypatch, tmp_path, apollo_db):
    from src import infra_words, infra_intent, prompt_security
    from src.apollo import frame, knows
    from src.memory import MemoryManager
    from tests.helpers.signed_in import ADMIN, signed_in
    from tests.test_apollo_frames_only_its_own_chat import _apollo_chat

    signed_in(monkeypatch, tmp_path / "auth")
    monkeypatch.setattr(knows, "_manager", MemoryManager(str(tmp_path)))
    wire.window = window
    task = "Which saved address belongs to Sample Cedar? Use only my saved map. Do not connect."
    rule = "Do not contact any device."
    address = "192.0.2.31"
    with apollo_db() as db:
        _apollo_chat(db, name="Sample Partner")
        knows.remember(ADMIN, rule, category="rule")
        db.commit()
        partner = frame.frame_messages(db, ADMIN, "s-apollo")
    messages = frame.into([
        {"role": "system", "content": prompt_security.UNTRUSTED_CONTEXT_POLICY},
        {"role": "user", "content": task}], partner)

    def saved(owner, words, *args, **kwargs):
        assert owner == ADMIN and words == task
        return (infra_intent.NetworkTurn(inventory=True, restricted=True),
                [prompt_security.own_context_message("infrastructure map", "Sample Cedar " + address),
                 prompt_security.turn_note_message("Use only the selected record.")])

    monkeypatch.setattr(infra_words, "for_turn", saved)
    names = {"infra", "apollo", "board", "manage_memory", "ask_user", "update_plan",
             "ui_control", "use_skill", "find_tools"}
    events = [e async for e in loop.stream_agent_loop(
        LOCAL, MODEL, messages, owner=ADMIN, session_id="s-apollo", max_rounds=10,
        relevant_tools=names, tool_policy=ToolPolicy(allowed_tools=sorted(names)))]
    if window == 4096:
        assert not wire.requests
        assert failures(events)[0]["code"] == "request_capacity"
        return
    assert not failures(events)
    [(_, model, sent, tools)] = wire.requests
    assert model == MODEL and {t["function"]["name"] for t in tools} == names
    users = " ".join(str(m["content"]) for m in sent if m["role"] == "user")
    system = " ".join(str(m["content"]) for m in sent if m["role"] == "system")
    assert all(s in users for s in (address, task, rule, "Sample Partner", "Open tasks:", "Voice:"))
    assert not any(s in system for s in (address, rule, "Sample Partner"))
    assert prompt_security.UNTRUSTED_CONTEXT_POLICY in system
    assert "[System prompt truncated" not in system
    assert all(address not in repr(call) and rule not in repr(call) for call in wire.summaries)
    if window:
        assert (len(json.dumps(sent)) + len(json.dumps(tools))) // 4 < window


@pytest.mark.asyncio
async def test_long_paste_keeps_every_row_and_the_requested_tool(wire, monkeypatch, tmp_path):
    from tests.helpers.signed_in import ADMIN, signed_in

    signed_in(monkeypatch, tmp_path / "auth")
    wire.native, wire.window = None, 8192
    task = "write a python script that totals these. " + "12.50 lunch, 3.10 coffee, 40.00 train. " * 400
    events = [e async for e in loop.stream_agent_loop(
        LOCAL, MODEL, [{"role": "user", "content": task}], owner=ADMIN,
        max_rounds=1, context_length=wire.window, tool_policy=ToolPolicy())]
    assert not failures(events)
    [(_, model, sent, tools)] = wire.requests
    assert model == MODEL and any(m["role"] == "user" and m["content"] == task for m in sent)
    assert {"python", "find_tools"} <= {t["function"]["name"] for t in tools}
    assert (len(json.dumps(sent)) + len(json.dumps(tools))) // 4 < wire.window


@pytest.mark.asyncio
async def test_a_correction_replaces_the_authorized_map_before_the_next_request(
        wire, monkeypatch, tmp_path):
    from src import infra_words, infra_intent, prompt_security
    from tests.helpers.signed_in import ADMIN, signed_in

    signed_in(monkeypatch, tmp_path / "auth")
    wire.window = None
    task = "Read only the saved record for Sample Cedar, without connecting."
    correction = "Use Sample Birch instead. Still no connection."
    session = "synthetic-scope"
    calls = []

    def saved(owner, words, *args, **kwargs):
        name, address = ("Sample Birch", "192.0.2.47") if "Birch" in words else ("Sample Cedar", "192.0.2.31")
        return (infra_intent.NetworkTurn(inventory=True, restricted=True, labels=frozenset({name})),
                [prompt_security.own_context_message("infrastructure map", name + " " + address),
                 prompt_security.turn_note_message("Use only the selected record.")])

    async def answer(url, model, messages, **kwargs):
        wire.requests.append(llm_core._sanitize_llm_messages(messages))
        if len(wire.requests) == 1:
            loop.submit_steer(session, correction)
            yield "data: " + json.dumps({"type": "tool_calls", "calls": [{
                "name": "infra", "id": "call_1",
                "arguments": json.dumps({"action": "show", "name": "Sample Cedar"})}]}) + "\n\n"
        else:
            yield 'data: {"delta":"Saved example only."}\n\n'
        yield "data: [DONE]\n\n"

    async def scripted(block, *args, **kwargs):
        calls.append(block.tool_type)
        return block.tool_type, {"output": "Sample record only."}

    monkeypatch.setattr(infra_words, "for_turn", saved)
    monkeypatch.setattr(llm_core, "stream_llm", answer)
    monkeypatch.setattr(loop, "execute_tool_block", scripted)
    try:
        events = [e async for e in loop.stream_agent_loop(
            LOCAL, MODEL, [{"role": "user", "content": task}], owner=ADMIN, session_id=session,
            tool_policy=ToolPolicy(allowed_tools=["infra"]), max_rounds=4)]
    finally:
        loop.take_steers(session)
    assert not failures(events) and calls == ["infra"]
    first, second = wire.requests
    assert "192.0.2.31" in json.dumps(first) and "192.0.2.47" not in json.dumps(first)
    assert "192.0.2.31" not in json.dumps(second) and "192.0.2.47" in json.dumps(second)
    assert all(s in json.dumps(second) for s in (task, correction))
    assert any(m["role"] == "tool" for m in second)
    assert any(m["role"] == "assistant" and m.get("tool_calls") for m in second)


@pytest.mark.asyncio
async def test_plan_receipt_and_native_schema_agree_after_filtering(wire, monkeypatch, tmp_path):
    import re
    from tests.helpers.signed_in import ADMIN, signed_in

    signed_in(monkeypatch, tmp_path / "auth")
    receipts = []

    def observe(**kwargs):
        if kwargs.get("suite"):
            receipts.append(kwargs["suite"])

    monkeypatch.setattr("src.events.record_run_config", observe)
    wire.window = 8192
    task = "Plan how to review the sample notes."
    events = [e async for e in loop.stream_agent_loop(
        LOCAL, MODEL, [{"role": "user", "content": task}], owner=ADMIN, max_rounds=5,
        plan_mode=True, tool_policy=ToolPolicy())]
    assert not failures(events)
    [(_, _, sent, tools)] = wire.requests
    [receipt] = receipts
    system = sent[0]["content"]
    names = {t["function"]["name"] for t in tools}
    assert loop.PLAN_MODE_DIRECTIVE in system
    assert names and names.isdisjoint(loop.plan_mode_disabled_tools())
    assert int(receipt["prompt_listed"]) == len(names)
    count = re.search(r"You have (\d+) of your (\d+) tools", system)
    assert count and tuple(map(int, count.groups())) == (len(names), int(receipt["candidates"]))


def test_subscription_history_keeps_tool_results_apart_from_user_instructions():
    from src.prompt_security import is_untrusted_context_content

    history = [{"role": "system", "content": "Keep the chosen scope."},
               {"role": "user", "content": "Read the sample."},
               {"role": "assistant", "content": None, "tool_calls": [
                   {"id": "call_1", "type": "function", "function": {
                       "name": "manage_notes", "arguments": '{"action":"list"}'}}]},
               {"role": "tool", "tool_call_id": "call_1", "content": "Sample tool result."},
               {"role": "user", "content": TASK}]
    payload = llm_core._build_chatgpt_responses_payload(
        "gpt-5", llm_core._sanitize_llm_messages(history), 0.2, 2048, stream=True)
    assert not payload.get("tools") and payload["instructions"] == "Keep the chosen scope."
    _, past, result, request = payload["input"]
    assert past["role"] == "assistant" and past["content"][0]["type"] == "output_text"
    assert past["content"][0]["text"].strip()
    assert is_untrusted_context_content(result["content"][0]["text"])
    assert "Sample tool result." in result["content"][0]["text"]
    assert request["role"] == "user" and request["content"][0]["text"] == TASK


@pytest.mark.asyncio
async def test_approved_plan_cannot_be_cut_before_its_last_constraint(wire):
    wire.window = 4096
    plan = "- [ ] Read the sample only.\n" * 800 + "- [ ] End by listing missing records."
    events = await ask(wire, system="", approved_plan=plan, tools=("read_file", "update_plan"))
    assert not wire.requests and not wire.told
    assert failures(events)[0]["code"] == "request_capacity"


@pytest.mark.asyncio
@pytest.mark.parametrize("task", ["hello", "Explain why the moon has phases."])
async def test_a_finetune_keeps_the_callers_role(wire, task):
    role = "Use the editor's selected language throughout."
    events = [e async for e in loop.stream_agent_loop(
        LOCAL, "pantheon-qwen3-general", [{"role": "system", "content": role},
                                          {"role": "user", "content": task}],
        owner="local", max_rounds=4)]
    assert not failures(events)
    [(_, _, sent, _)] = wire.requests
    assert role in sent[0]["content"] and sent[0]["role"] == "system"
    assert task in sent[-1]["content"]


@pytest.mark.asyncio
async def test_unknown_model_still_obeys_explicit_input_limit(wire, monkeypatch):
    from src import context_budget
    wire.window = None
    monkeypatch.setattr(context_budget, "resolve_agent_input_budget_setting",
                        lambda owner: SimpleNamespace(value=120))
    events = await ask(wire, tools=("read_file",), system="Keep all operations private.")
    assert not wire.requests and not wire.told
    assert failures(events)[0]["code"] == "request_capacity"


@pytest.mark.asyncio
@pytest.mark.parametrize("words", [
    "Explain the attached sample.",
    "Create a document using the attached text.",
    "Make a note from the attached sample.",
])
@pytest.mark.parametrize("multipart", [False, True])
async def test_finetune_retains_attachment_and_text_until_sanitization(wire, words, multipart):
    from src.attachment_refs import SAID_WITH_ATTACHMENTS

    sample = "Sample text: hello!"
    content = ([{"type": "text", "text": words}, {"type": "text", "text": sample}]
               if multipart else words + "\n\n" + sample)
    messages = [{"role": "system", "content": "Use only the supplied sample."},
                {"role": "user", "content": content, "metadata": {SAID_WITH_ATTACHMENTS: words}}]
    events = [e async for e in loop.stream_agent_loop(
        LOCAL, "pantheon-qwen3-general", messages, owner="local", max_rounds=4)]
    assert not failures(events)
    [(_, model, sent, tools)] = wire.requests
    assert model == "pantheon-qwen3-general" and not tools
    assert sent[-1] == {"role": "user", "content": content}
    assert all("metadata" not in message for message in sent)


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [120, 2048, 0])
async def test_direct_greeting_respects_the_operators_input_limit(wire, monkeypatch, limit):
    from src import context_budget

    wire.window = None
    monkeypatch.setattr(context_budget, "resolve_agent_input_budget_setting",
                        lambda owner: SimpleNamespace(value=limit))
    messages = [{"role": "system", "content": "Keep this role only. " * 100},
                {"role": "user", "content": "hello"}]
    events = [e async for e in loop.stream_agent_loop(
        LOCAL, MODEL, messages, owner="local", max_rounds=4,
        on_model_call=lambda *a: wire.told.append(a))]
    if limit == 120:
        assert not wire.requests and not wire.told
        assert failures(events)[0]["code"] == "request_capacity"
    else:
        assert not failures(events)
        [(_, _, sent, tools)] = wire.requests
        assert sent == messages and not tools and len(wire.told) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("cap", [None, 4096])
async def test_a_single_step_can_keep_a_fitting_table_with_its_chosen_tool(wire, monkeypatch, cap):
    from src import context_budget

    wire.window = 8192
    if cap:
        monkeypatch.setattr(context_budget, "resolve_agent_input_budget_setting",
                            lambda owner: SimpleNamespace(value=cap))
    task = ("Report the exact total across every row in this table. No other actions.\n"
            + "12.50 lunch, 3.10 coffee, 40.00 train.\n" * 300)
    events = await ask(wire, task=task, tools=("read_file",), max_tokens=2048)
    if cap:
        assert not wire.requests and not wire.told
        assert failures(events)[0]["code"] == "request_capacity"
        return
    assert not failures(events)
    [(_, _, sent, tools)] = wire.requests
    assert sent[-1] == {"role": "user", "content": task}
    assert [t["function"]["name"] for t in tools] == ["read_file"]
    assert (len(json.dumps(sent)) + len(json.dumps(tools))) // 4 + 2048 < wire.window
