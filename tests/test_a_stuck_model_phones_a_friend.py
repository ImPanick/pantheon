# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2590`. A model that gets stuck phones another model for help.

The owner, 2026-12-19: *"When someone uses an LLM and it gets stuck, let it ask
another model for help (including API to API ones, with consent).. Full
interaction including from within all associated systems.."* and *"If the LLM
is using shell and gets stumped by a problem, they summon something to help."*

Before this row `ask_teacher` was offered 20 times and called 0
(`GAP-ANALYSIS.md`): its `auto` answered "No teacher model configured" on a
default install, it sent only the question, and it phoned a paid model with
nobody asked. These cases drive the module and the loop that run it.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from src import agent_loop
from src import phone_a_friend as paf
from src.tool_approvals import tool_approval_store


LOCAL = "http://127.0.0.1:1234/v1"
CLOUD = "https://api.example-provider.test/v1"


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    paf.forget_picks()
    monkeypatch.setattr(paf, "_route_allowed", lambda url: True)
    monkeypatch.setattr(paf, "_billed", lambda url: url.startswith("https://"))
    yield
    paf.forget_picks()


def _settings(monkeypatch, **values):
    import src.settings as settings
    monkeypatch.setattr(settings, "get_setting", lambda k, d=None: values.get(k, d))


def _reachable(monkeypatch, rows, ranks=None):
    """rows: (url, model, endpoint). ranks: model -> local rank."""
    monkeypatch.setattr(paf, "_reachable", lambda owner: [(u, {"x": "h"}, m, e) for u, m, e in rows])
    ranks = ranks or {}
    monkeypatch.setattr(paf, "_local_rank", lambda url, model: ranks.get(model, 1))


# ── who to phone ─────────────────────────────────────────────────────────────


def test_with_nothing_configured_the_best_other_local_model_is_phoned(monkeypatch):
    # The default install the gap analysis measured: no teacher_model. The
    # model that is stuck is never its own friend, a loaded one beats one that
    # must load, and local beats an API model.
    _settings(monkeypatch)
    _reachable(monkeypatch, [
        (LOCAL, "qwen3-8b", "Cybertooth"),
        (LOCAL, "gemma-27b", "Cybertooth"),
        (LOCAL, "glm-4.6-355b", "Cybertooth"),
        (CLOUD, "frontier-large", "Provider"),
    ], ranks={"qwen3-8b": 0, "gemma-27b": 0, "glm-4.6-355b": 3})
    friend = paf.pick_friend("auto", owner="me", student_url=LOCAL, student_model="qwen3-8b")
    assert (friend.model, friend.billed) == ("gemma-27b", False)
    assert friend.why == "already loaded on your server"


def test_an_api_model_is_phoned_before_a_local_one_that_needs_an_unload(monkeypatch):
    _settings(monkeypatch)
    _reachable(monkeypatch, [
        (LOCAL, "glm-4.6-355b", "Cybertooth"),
        (CLOUD, "frontier-large", "Provider"),
    ], ranks={"glm-4.6-355b": 3})
    friend = paf.pick_friend("auto", owner="me", student_url=LOCAL, student_model="qwen3-8b")
    assert (friend.model, friend.billed) == ("frontier-large", True)


def test_the_friend_in_settings_wins_unless_it_is_the_model_that_is_stuck(monkeypatch):
    import src.ai_interaction as ai
    _settings(monkeypatch, teacher_model="frontier-large@Provider")
    monkeypatch.setattr(ai, "_resolve_model",
                        lambda spec, owner=None: (CLOUD, spec.split("@")[0], {}))
    _reachable(monkeypatch, [(LOCAL, "gemma-27b", "Cybertooth")], ranks={"gemma-27b": 0})
    friend = paf.pick_friend("auto", owner="me", student_url=LOCAL, student_model="qwen3-8b")
    assert friend.model == "frontier-large" and friend.why == "your friend in Settings"
    paf.forget_picks()
    friend = paf.pick_friend("", owner="me", student_url=CLOUD, student_model="frontier-large")
    assert friend.model == "gemma-27b"


def test_nobody_to_phone_is_none_and_never_a_non_chat_model(monkeypatch):
    _settings(monkeypatch)
    _reachable(monkeypatch, [(LOCAL, "qwen3-8b", "Cybertooth")])
    assert paf.pick_friend("auto", student_url=LOCAL, student_model="qwen3-8b") is None
    assert paf._NOT_CHAT.search("text-embedding-3-large")
    assert paf._NOT_CHAT.search("whisper-large-v3")
    assert not paf._NOT_CHAT.search("gemma-27b")


def test_a_route_the_turn_refuses_is_never_picked(monkeypatch):
    # A local-only space: the cloud friend is not phoned (`route_locality`).
    _settings(monkeypatch)
    monkeypatch.setattr(paf, "_route_allowed", lambda url: not url.startswith("https://"))
    _reachable(monkeypatch, [(CLOUD, "frontier-large", "Provider")])
    assert paf.pick_friend("auto", student_url=LOCAL, student_model="qwen3-8b") is None


# ── the run's record of itself ───────────────────────────────────────────────


def test_three_failed_steps_in_a_row_are_stuck_and_a_success_starts_again():
    ctx = paf.FriendContext()
    for _ in range(2):
        ctx.note("bash", "make", {"output": "error: no rule", "exit_code": 2})
    assert ctx.stuck() is None
    ctx.note("bash", "make test", {"output": "ok", "exit_code": 0})
    for _ in range(3):
        ctx.note("bash", "make", {"output": "error: no rule", "exit_code": 2})
    assert ctx.stuck() == "3 steps in a row failed (last: bash)"
    # A refusal is the person's answer, not a failure of the work; a friend's
    # own answer is not a step of the work.
    ctx2 = paf.FriendContext()
    for _ in range(3):
        ctx2.note("bash", "rm -rf x", {"error": "held", "blocked": True, "exit_code": 1})
    ctx2.note("ask_teacher", "auto\nhelp", {"error": "x", "exit_code": 1})
    assert ctx2.stuck() is None and len(ctx2.steps) == 3


def test_what_the_friend_is_told_is_the_request_the_steps_and_the_problem():
    secret = "sk-live-4f9a8b7c6d5e4f3a2b1c"
    ctx = paf.FriendContext(messages=[{"role": "user", "content": "Get the API service building"}])
    ctx.note("bash", "make build", {"output": "cc: fatal error: foo.h: No such file", "exit_code": 1})
    ctx.note("bash", f'curl -H "Authorization: Bearer {secret}" https://x.test',
             {"output": "401", "exit_code": 22})
    msgs = paf.friend_messages("Which package has foo.h?", ctx)
    text = msgs[1]["content"]
    assert msgs[0]["content"] == paf.FRIEND_SYSTEM_PROMPT
    assert "Get the API service building" in text
    assert "make build" in text and "FAILED: cc: fatal error: foo.h" in text
    assert "Which package has foo.h?" in text
    assert secret not in text and "withheld" in text


# ── consent ──────────────────────────────────────────────────────────────────


def test_a_paid_friend_is_asked_about_every_time_and_a_local_one_is_not(monkeypatch):
    from src.tool_capabilities import self_escalation_for
    _settings(monkeypatch)
    _reachable(monkeypatch, [(CLOUD, "frontier-large", "Provider")])
    paf.warm("ask_teacher", "auto\nstuck on foo.h")
    esc = self_escalation_for("ask_teacher", "auto\nstuck on foo.h")
    assert esc is not None and esc.only_you == "Only you can spend on a paid model"
    assert "frontier-large on Provider" in esc.words and "billed to you" in esc.words
    paf.forget_picks()
    _reachable(monkeypatch, [(LOCAL, "gemma-27b", "Cybertooth")])
    paf.warm("ask_teacher", "auto\nstuck on foo.h")
    assert self_escalation_for("ask_teacher", "auto\nstuck on foo.h") is None
    # The gate runs on the event loop and opens no database: a pick it hasn't
    # seen made (no `warm`) fails high, and the card asks.
    paf.forget_picks()
    esc = self_escalation_for("ask_teacher", "auto\nstuck on foo.h")
    assert esc is not None and "another model" in esc.words


# ── the call ─────────────────────────────────────────────────────────────────


def test_a_call_answers_with_who_was_phoned_and_records_no_address(monkeypatch):
    import src.llm_core as llm_core
    import src.events as events
    _settings(monkeypatch)
    _reachable(monkeypatch, [(CLOUD + "?key=abc", "frontier-large", "Provider")])
    sent = {}

    async def fake_call(url, model, messages, headers=None, timeout=None, **k):
        sent.update(url=url, model=model, messages=messages)
        return "Install libfoo-dev, then re-run make."

    recorded = []
    monkeypatch.setattr(llm_core, "llm_call_async", fake_call)
    monkeypatch.setattr(events, "record_event", lambda kind, **k: recorded.append((kind, k)) or True)
    ctx = paf.FriendContext(owner="me", messages=[{"role": "user", "content": "build it"}])
    paf.bind_friend_context(ctx)
    try:
        result = asyncio.run(paf.phone("auto\nfoo.h is missing", owner="me", session_id="s"))
    finally:
        paf.bind_friend_context(None)
    assert result["response"] == "Install libfoo-dev, then re-run make."
    assert result["friend"]["model"] == "frontier-large" and result["friend"]["billed"] is True
    assert result["friend"]["endpoint_url"] == CLOUD          # query (a key) stripped
    assert sent["messages"][0]["content"] == paf.FRIEND_SYSTEM_PROMPT
    assert ctx.phoned == 1
    (kind, row), = recorded
    assert kind == "friend_call" and row["name"] == "frontier-large"
    assert "endpoint_url" not in json.dumps(row) and "example-provider" not in json.dumps(row)
    frame = paf.spend_frame(result)
    assert frame["type"] == "friend_spend" and frame["input_tokens"] > 0


def test_nobody_to_phone_says_so_in_a_sentence(monkeypatch):
    _settings(monkeypatch)
    _reachable(monkeypatch, [])
    result = asyncio.run(paf.phone("auto\nhelp", owner="me"))
    assert result["exit_code"] == 1 and "nobody to phone" in result["error"]


def test_the_tool_is_the_same_door(monkeypatch):
    from src.agent_tools.model_interaction_tools import ask_teacher

    async def fake_phone(content, owner=None, session_id=None):
        return {"called": (content, owner, session_id)}

    monkeypatch.setattr(paf, "phone", fake_phone)
    assert asyncio.run(ask_teacher("auto\nx", "s", owner="me")) == {"called": ("auto\nx", "me", "s")}


# ── through the loop ─────────────────────────────────────────────────────────


def _events(chunks):
    out = []
    for chunk in chunks:
        if chunk.startswith("data: ") and not chunk.startswith("data: [DONE]"):
            try:
                out.append(json.loads(chunk[6:]))
            except json.JSONDecodeError:
                pass
    return out


def _plan(n):
    return '```update_plan\n{"plan":"- [ ] try way %d"}\n```' % n


def _drive(monkeypatch, replies, *, friend, results=None, settings=None, session_id=None,
           max_rounds=8):
    """`stream_agent_loop` with a scripted model, a scripted tool and a picked
    friend. Every request the model is sent and every call that ran are kept."""
    settings = settings or {}
    monkeypatch.setattr(agent_loop, "get_setting", lambda k, d=None: settings.get(k, d), raising=False)
    monkeypatch.setattr(agent_loop, "get_mcp_manager", lambda: None, raising=False)
    monkeypatch.setattr(agent_loop, "estimate_tokens", lambda *a, **k: 10, raising=False)
    monkeypatch.setattr(agent_loop, "blocked_tools_for_owner", lambda o: set(), raising=False)
    monkeypatch.setattr(paf, "_pick", lambda *a, **k: friend)
    queue = list(replies)
    requests, executed = [], []

    async def fake_stream(*a, **k):
        requests.append(json.dumps([a, k], default=str))
        text = queue.pop(0) if len(queue) > 1 else queue[0]
        yield f"data: {json.dumps({'delta': text})}\n\n"
        yield "data: [DONE]\n\n"

    async def fake_execute(block, *_a, **_k):
        executed.append((block.tool_type, block.content))
        if block.tool_type == "ask_teacher":
            return ("ask_teacher: friend", {
                "model": friend.model, "response": "Use the plan from step 1, it was right.",
                "teacher": True,
                "friend": {"model": friend.model, "billed": friend.billed,
                           "input_tokens": 40, "output_tokens": 9, "endpoint_url": friend.url},
            })
        return (block.tool_type, (results or {}).get(block.tool_type,
                                                     {"error": "plan rejected", "exit_code": 1}))

    monkeypatch.setattr(agent_loop, "stream_llm_with_fallback", fake_stream, raising=False)
    monkeypatch.setattr(agent_loop, "execute_tool_block", fake_execute, raising=False)

    async def drain():
        return [c async for c in agent_loop.stream_agent_loop(
            LOCAL, "small-local-model",
            [{"role": "user", "content": "plan the release"}],
            max_rounds=max_rounds, relevant_tools={"update_plan"}, session_id=session_id,
        )]

    return _events(asyncio.run(drain())), executed, requests


LOCAL_FRIEND = paf.Friend(url=LOCAL, model="gemma-27b", headers={}, endpoint_label="Cybertooth",
                          billed=False, why="already loaded on your server")
PAID_FRIEND = paf.Friend(url=CLOUD, model="frontier-large", headers={}, endpoint_label="Provider",
                         billed=True, why="an API model")


def test_three_failed_steps_phone_a_local_friend_and_the_model_reads_the_answer(monkeypatch):
    events, executed, requests = _drive(
        monkeypatch, [_plan(1), _plan(2), _plan(3), "Done, with the friend's help."],
        friend=LOCAL_FRIEND)
    calls = [c for c in executed if c[0] == "ask_teacher"]
    assert len(calls) == 1, executed
    spec, problem = paf.parse_call(calls[0][1])
    assert spec == "gemma-27b@Cybertooth"
    assert "3 steps in a row failed (last: update_plan)" in problem
    starts = [e for e in events if e.get("type") == "tool_start" and e.get("tool") == "ask_teacher"]
    outputs = [e for e in events if e.get("type") == "tool_output" and e.get("tool") == "ask_teacher"]
    assert starts and starts[0]["friend"] is True
    assert outputs and "Use the plan from step 1" in outputs[0]["output"]
    spend = [e for e in events if e.get("type") == "friend_spend"]
    assert spend == [{"type": "friend_spend", "model": "gemma-27b", "billed": False,
                      "input_tokens": 40, "output_tokens": 9, "endpoint_url": LOCAL}]
    # The request after the friend carries its answer; the one before did not.
    assert "Use the plan from step 1" in requests[-1]
    assert "Use the plan from step 1" not in requests[2]
    persisted = next(e for e in events if e.get("type") == "metrics")["data"]["tool_events"]
    assert any(t.get("tool") == "ask_teacher" and t.get("friend") for t in persisted)


def test_a_paid_friend_waits_for_the_person_on_a_card(monkeypatch):
    events, executed, requests = _drive(
        monkeypatch, [_plan(1), _plan(2), _plan(3), "should not be asked"],
        friend=PAID_FRIEND, session_id="sess-friend")
    assert [c for c in executed if c[0] == "ask_teacher"] == []
    asks = [e for e in events if e.get("type") == "ask_user"]
    assert len(asks) == 1
    pending = tool_approval_store.get(asks[0]["data"]["approval_id"]) if hasattr(
        tool_approval_store, "get") else None
    card = next(e for e in events if e.get("type") == "tool_output" and e.get("tool") == "ask_teacher")
    assert card["ask_user"]["approval_id"] == asks[0]["data"]["approval_id"]
    assert "frontier-large@Provider" in card["command"]
    said = "".join(e.get("delta", "") for e in events)
    assert "frontier-large on Provider could help" in said and "needs your OK" in said
    assert len(requests) == 3, "the turn waits for the card"
    if pending is not None:
        assert pending.tool_name == "ask_teacher"


def test_no_card_is_minted_where_nobody_can_answer_it(monkeypatch):
    # No chat (a run with no session): the paid friend is not phoned and the
    # run goes on as it would have.
    events, executed, _ = _drive(
        monkeypatch, [_plan(1), _plan(2), _plan(3), "Here's where it stands."],
        friend=PAID_FRIEND)
    assert [e for e in events if e.get("type") == "ask_user"] == []
    assert [c for c in executed if c[0] == "ask_teacher"] == []


def test_the_switch_off_phones_nobody(monkeypatch):
    events, executed, _ = _drive(
        monkeypatch, [_plan(1), _plan(2), _plan(3), "Here's where it stands."],
        friend=LOCAL_FRIEND, settings={"friend_when_stuck": False})
    assert [c for c in executed if c[0] == "ask_teacher"] == []


def test_going_round_in_circles_phones_a_friend_before_the_run_is_stopped(monkeypatch):
    # The same call over and over, each one answered: the loop-breaker's case.
    # The first trip phones a friend and the run carries on; the second stops
    # it as before.
    same = _plan(7)
    events, executed, _ = _drive(
        monkeypatch, [same] * 14 + ["Here's where it stands."], friend=LOCAL_FRIEND,
        results={"update_plan": {"output": "ok", "exit_code": 0}}, max_rounds=14)
    calls = [c for c in executed if c[0] == "ask_teacher"]
    assert len(calls) == 1
    assert "repeating the same tool calls" in paf.parse_call(calls[0][1])[1]
    stops = [e for e in events if e.get("type") == "loop_breaker_triggered"]
    assert len(stops) == 1
    first_friend = next(i for i, e in enumerate(events)
                        if e.get("type") == "tool_start" and e.get("tool") == "ask_teacher")
    assert first_friend < events.index(stops[0])


def test_local_advice_has_its_own_receipt_and_only_the_current_problem(monkeypatch):
    from src import events, llm_core, route_locality
    from src.agent_tools.model_interaction_tools import ask_teacher
    _settings(monkeypatch)
    # The other tests stub route selection. Exercise the real guard here,
    # with an inventory and completions implemented wholly in memory.
    monkeypatch.setattr(paf, "_route_allowed", route_locality.allowed)
    _reachable(monkeypatch, [(CLOUD, "cloud-model", "External"), (LOCAL, "primary-local", "Lab"),
                             (LOCAL, "second-local", "Lab")])
    calls, receipts = [], []

    async def consult(url, model, messages, headers=None, timeout=None, **options):
        calls.append((url, model, messages, options))
        return "Read the current sample and check the total."

    monkeypatch.setattr(llm_core, "llm_call_async", consult)
    monkeypatch.setattr(events, "record_event", lambda kind, **row: receipts.append((kind, row)) or True)
    ctx = paf.FriendContext(owner="sample-owner", session_id="sample-chat", student_url=LOCAL,
                            student_model="primary-local", messages=[
                                {"role": "system", "content": "Unrelated system context"},
                                {"role": "user", "content": "Unrelated earlier request"},
                                {"role": "assistant", "content": "Earlier response"},
                                {"role": "user", "content": "Check the sample total."}])
    for _ in range(3):
        ctx.note("web_fetch", "sample", {"error": "Source unavailable", "exit_code": 1})
    blocked = ctx.stuck()
    assert blocked
    paf.bind_friend_context(ctx)
    try:
        guard = route_locality.RouteGuard(local_only=True, external_tools=False)
        with route_locality.guard_scope(guard):
            reply = asyncio.run(ask_teacher("auto\nHow can I check the total?", ctx.session_id, owner=ctx.owner))
            ctx.note("ask_teacher", "auto", reply)
            assert ctx.stuck() == blocked
            assert route_locality.current_guard() is guard and not route_locality.allowed(CLOUD)
            paf.forget_picks()
            _reachable(monkeypatch, [(CLOUD, "cloud-model", "External"), (LOCAL, "primary-local", "Lab")])
            missing = asyncio.run(ask_teacher("auto\nCheck again.", ctx.session_id, owner=ctx.owner))
            assert missing.get("exit_code") == 1
    finally:
        paf.bind_friend_context(None)
    (url, model, messages, options), = calls
    assert (url, model) == (LOCAL, "second-local")
    assert [m["role"] for m in messages] == ["system", "user"]
    text = messages[-1]["content"]
    assert "Check the sample total." in text and text.count("FAILED:") == 3
    assert "Unrelated" not in text and "Earlier response" not in text
    assert not options.get("tools") and reply.get("teacher") and not reply["friend"]["billed"]
    (kind, receipt), = receipts
    assert kind == "friend_call" and receipt["outcome"] == "ok"
    assert (receipt["owner"], receipt["session_id"], receipt["name"]) == ("sample-owner", "sample-chat", model)
    assert all(value not in str(receipt) for value in [LOCAL, CLOUD, "Source unavailable", reply["response"]])
