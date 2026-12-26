# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2941`. A model answers whatever fields its maker has stopped taking.

Every newer Claude outside Opus refused every call that carried a temperature
(scheduled tasks, Deep Research, the endpoint test); GPT-6 refused every call
that carried a length; Kimi K3 refused both chat and test. And a side call that
asks for a yes in 20 tokens got HTTP 200 with nothing in it from any model that
reasons first, because the reasoning is counted against the 20.

The stand-ins below refuse what the providers' own documents say they refuse
(read 2026-12-26), in the providers' words, and one of them is a provider this
code has never heard of. Every request goes through the real doors.
"""
import asyncio
import json
import re

import httpx
import pytest

from src import llm_core, model_context, model_request_rules as rules

ANTHROPIC = "https://api.anthropic.com/v1/messages"
OPENAI = "https://api.openai.com/v1/chat/completions"
MOONSHOT = "https://api.moonshot.ai/v1/chat/completions"
UNKNOWN = "https://api.newlab.example/v1/chat/completions"
SAY = [{"role": "user", "content": "Is it raining? yes or no"}]


class Provider:
    """A strict server: `refuse(body)` is an error text or None, `reasons` is
    how many tokens it spends before the first word of an answer."""

    def __init__(self, refuse=lambda body: None, reasons=0):
        self.refuse, self.reasons, self.seen = refuse, reasons, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.seen.append(body)
        why = self.refuse(body)
        if why:
            return httpx.Response(400, json={"error": {"type": "invalid_request_error", "message": why}})
        room = body.get("max_tokens") or body.get("max_completion_tokens") or 10**6
        cut = room <= self.reasons
        text = "" if cut else "yes"
        if "anthropic" in request.url.host:
            blocks = [{"type": "thinking", "thinking": "", "signature": "s"}] if self.reasons else []
            blocks += [{"type": "text", "text": text}] if text else []
            stop = "max_tokens" if cut else "end_turn"
            if not body.get("stream"):
                return httpx.Response(200, json={"model": body["model"], "content": blocks, "stop_reason": stop})
            events = [{"type": "message_start", "message": {"model": body["model"], "usage": {"input_tokens": 9}}}]
            if text:
                events += [{"type": "content_block_start", "index": 0, "content_block": {"type": "text"}},
                           {"type": "content_block_delta", "index": 0,
                            "delta": {"type": "text_delta", "text": text}}]
            events += [{"type": "message_delta", "delta": {"stop_reason": stop}, "usage": {"output_tokens": 3}},
                       {"type": "message_stop"}]
        else:
            stop = "length" if cut else "stop"
            if not body.get("stream"):
                return httpx.Response(200, json={"choices": [
                    {"message": {"content": text or None}, "finish_reason": stop}]})
            events = [{"choices": [{"delta": {"content": text}, "finish_reason": None}]},
                      {"choices": [{"delta": {}, "finish_reason": stop}],
                       "usage": {"prompt_tokens": 9, "completion_tokens": 3}}]
        lines = "".join(f"data: {json.dumps(e)}\n\n" for e in events)
        return httpx.Response(200, text=lines + "data: [DONE]\n\n",
                              headers={"content-type": "text/event-stream"})


@pytest.fixture(autouse=True)
def _nothing_learned_before():
    rules.forget()
    llm_core._response_cache.clear()
    yield
    rules.forget()


@pytest.fixture
def serve(monkeypatch):
    """Put a stand-in where every model request goes out: all three doors."""
    def _serve(provider):
        transport = httpx.MockTransport(provider)
        monkeypatch.setattr(llm_core, "_client_for", lambda _u: httpx.AsyncClient(transport=transport))
        monkeypatch.setattr(llm_core, "_post_routed", lambda url, headers=None, **kw: httpx.Client(
            transport=transport).post(url, headers=headers, json=kw.get("json")))
        return provider
    return _serve


def _ask(door, url, model, **kw):
    if door == "sync":
        return llm_core.llm_call(url, model, SAY, **kw)
    if door == "async":
        return asyncio.run(llm_core.llm_call_async(url, model, SAY, **kw))

    async def _stream():
        out = ""
        async for chunk in llm_core.stream_llm(url, model, SAY, **kw):
            assert not chunk.startswith("event: error"), chunk
            for line in chunk.splitlines():
                if line.startswith('data: {"delta"'):
                    out += json.loads(line[6:])["delta"]
        return out
    return asyncio.run(_stream())


DOORS = pytest.mark.parametrize("door", ["sync", "async", "stream"])


def _anthropic(body):
    """Anthropic, 2026-12: models after 4.6 take no sampling field."""
    old = re.search(r"claude-(3-|(?:opus|sonnet|haiku)-4(?:-[0-6])?(?:$|-2))", body["model"])
    for field in ("temperature", "top_p", "top_k"):
        if field in body and (not old or body[field] is None):
            return f"`{field}` is deprecated for this model."
    return None


@DOORS
@pytest.mark.parametrize("model", [
    "claude-sonnet-5", "claude-sonnet-5-5", "claude-sonnet-5-6", "claude-haiku-5-5",
    "claude-opus-4-7", "claude-opus-5-6", "claude-fable-5", "claude-fable-5-2",
    "claude-mythos-5-2", "claude-mythos-preview", "claude-sonnet-7",
])
def test_every_newer_claude_answers_a_call_with_a_temperature(serve, door, model):
    p = serve(Provider(_anthropic, reasons=900))
    assert _ask(door, ANTHROPIC, model, temperature=0.3) == "yes"
    assert len(p.seen) == 1, "known by name: no refused request first"


@DOORS
@pytest.mark.parametrize("model", ["claude-opus-4-6", "claude-sonnet-4-6", "claude-haiku-4-5",
                                   "claude-3-5-sonnet-20241022", "claude-opus-4-20250514"])
def test_an_older_claude_still_gets_the_temperature_asked_for(serve, door, model):
    p = serve(Provider(_anthropic))
    assert _ask(door, ANTHROPIC, model, temperature=0.3) == "yes"
    assert p.seen[0]["temperature"] == 0.3
    # No temperature is no field: `null` is refused like any other bad value.
    assert _ask(door, ANTHROPIC, model, temperature=None) == "yes"
    assert "temperature" not in p.seen[-1]


@DOORS
def test_a_claude_behind_another_host_is_the_same_claude(serve, door):
    p = serve(Provider(_anthropic))
    assert _ask(door, "https://openrouter.ai/api/v1/chat/completions",
                "anthropic/claude-sonnet-5.6", temperature=0.3) == "yes"
    assert len(p.seen) == 1
    # A local model *named after* one is not one, and keeps its temperature.
    p.refuse = lambda body: None
    _ask(door, "http://127.0.0.1:9/v1/chat/completions", "qwen3-claude-opus-4.7-distill", temperature=0.3)
    assert p.seen[-1]["temperature"] == 0.3


def _gpt6(body):
    if "max_tokens" in body:
        return ("Unsupported parameter: 'max_tokens' is not supported with this model. "
                "Use 'max_completion_tokens' instead.")


@DOORS
def test_gpt6_is_asked_for_a_length_in_the_field_it_takes(serve, door):
    p = serve(Provider(_gpt6))
    assert _ask(door, OPENAI, "gpt-6.2-sol", max_tokens=5000) == "yes"
    assert len(p.seen) == 1


def _kimi(body):
    if "temperature" in body:
        return "invalid temperature: only 1 is allowed for this model"


@DOORS
@pytest.mark.parametrize("model", ["kimi-k2.6", "kimi-k2.7-code", "kimi-k3", "kimi-k3.1-pro"])
def test_every_kimi_moonshot_fixes_answers(serve, door, model):
    p = serve(Provider(_kimi))
    assert _ask(door, MOONSHOT, model, temperature=0.3) == "yes"
    assert len(p.seen) == 1


# ── a provider nobody told this code about ──────────────────────────────────

REFUSALS = {
    "openai": "Unsupported value: 'temperature' does not support 0.3 with this model. "
              "Only the default (1) value is supported.",
    "anthropic": "`temperature` is deprecated for this model.",
    "moonshot": "invalid temperature: only 1 is allowed for this model",
    "pydantic": "[{'type': 'extra_forbidden', 'loc': ('body', 'temperature'), "
                "'msg': 'Extra inputs are not permitted', 'input': 0.3}]",
    "xai": "Argument not supported on this model: temperature",
}


@DOORS
@pytest.mark.parametrize("words", sorted(REFUSALS))
def test_a_model_nobody_listed_answers_once_its_server_has_said_why(serve, door, words):
    p = serve(Provider(lambda body: REFUSALS[words] if "temperature" in body else None))
    assert _ask(door, UNKNOWN, "newlab-1", temperature=0.3) == "yes"
    assert ["temperature" in b for b in p.seen] == [True, False]
    # Remembered: the next call is not refused first.
    llm_core._response_cache.clear()
    assert _ask(door, UNKNOWN, "newlab-1", temperature=0.4) == "yes"
    assert len(p.seen) == 3
    # For that model at that address, and no other.
    p.refuse = lambda body: None
    _ask(door, UNKNOWN, "newlab-2", temperature=0.3)
    assert p.seen[-1]["temperature"] == 0.3


@DOORS
def test_a_length_field_a_server_renamed_is_renamed(serve, door):
    p = serve(Provider(_gpt6))
    assert _ask(door, UNKNOWN, "newlab-1", max_tokens=5000, temperature=0.3) == "yes"
    assert p.seen[-1]["max_completion_tokens"] == 5000 and p.seen[-1]["temperature"] == 0.3
    assert len(p.seen) == 2


def test_two_fields_refused_one_after_the_other_are_both_left_out(serve):
    def refuse(body):
        return _gpt6(body) or _kimi(body)
    p = serve(Provider(refuse))
    assert _ask("async", UNKNOWN, "newlab-1", max_tokens=5000, temperature=0.3) == "yes"
    assert len(p.seen) == 3


@pytest.mark.parametrize("why", [
    # The person's number is wrong, not the field: said, not hidden.
    "temperature must be between 0 and 2",
    "temperature: Input should be less than or equal to 1",
    # Another reason, from a server that prints the request back at you.
    "context length exceeded. request was {'model': 'newlab-1', 'temperature': 0.3, 'top_p': 1}",
    "model not found",
])
@pytest.mark.parametrize("door", ["sync", "async"])
def test_a_refusal_about_something_else_is_reported(serve, door, why):
    from fastapi import HTTPException
    p = serve(Provider(lambda body: why))
    with pytest.raises(HTTPException):
        _ask(door, UNKNOWN, "newlab-1", temperature=0.3)
    assert len(p.seen) == 1


def test_a_server_that_refuses_whatever_is_sent_is_asked_a_bounded_number_of_times(serve):
    from fastapi import HTTPException
    p = serve(Provider(lambda body: "`temperature` is deprecated for this model."))
    with pytest.raises(HTTPException):
        _ask("async", UNKNOWN, "newlab-1", temperature=0.3)
    assert len(p.seen) == 2


# ── room to reason ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("door", ["sync", "async"])
@pytest.mark.parametrize("url,model,first_time", [
    (ANTHROPIC, "claude-sonnet-5-6", True), (OPENAI, "gpt-5.5", True), (OPENAI, "o3", True),
    # Nobody listed it: asked once, seen to answer nothing, asked again with room.
    (UNKNOWN, "newlab-1", False), (ANTHROPIC, "claude-opus-4-8", False),
])
def test_a_short_side_call_reaches_an_answer(serve, door, url, model, first_time):
    p = serve(Provider(reasons=900))
    assert _ask(door, url, model, max_tokens=20) == "yes"
    assert len(p.seen) == (1 if first_time else 2)
    llm_core._response_cache.clear()
    assert _ask(door, url, model, max_tokens=50) == "yes"
    assert len(p.seen) == (2 if first_time else 3), "remembered"


def test_a_model_that_does_not_reason_keeps_its_short_length(serve):
    p = serve(Provider())
    for url, model in ((OPENAI, "gpt-4o"), (OPENAI, "gpt-5-chat-latest"),
                       (ANTHROPIC, "claude-haiku-4-5"), (UNKNOWN, "newlab-1")):
        _ask("async", url, model, max_tokens=20)
        sent = p.seen[-1]
        assert (sent.get("max_tokens") or sent.get("max_completion_tokens")) == 20, model


def test_a_length_a_person_set_is_sent_as_they_set_it(serve):
    p = serve(Provider(reasons=900))
    assert _ask("async", ANTHROPIC, "claude-sonnet-5-6", max_tokens=300, max_tokens_floor=300) == ""
    assert [b["max_tokens"] for b in p.seen] == [300]


def test_the_receipt_says_what_was_sent(serve):
    serve(Provider(_kimi))
    assert llm_core._sent_sampling(UNKNOWN, "newlab-1", 0.3, 100)["temperature"] == 0.3
    _ask("async", UNKNOWN, "newlab-1", temperature=0.3)
    assert "temperature" not in llm_core._sent_sampling(UNKNOWN, "newlab-1", 0.3, 100)


# ── why it stopped ──────────────────────────────────────────────────────────

def test_claude_says_why_it_stopped_in_everyones_words(serve):
    serve(Provider(reasons=900))

    async def _usage():
        async for chunk in llm_core.stream_llm(ANTHROPIC, "claude-opus-5-6", SAY,
                                               max_tokens=300, max_tokens_floor=300):
            if '"type": "usage"' in chunk:
                return json.loads(chunk[6:])["data"]
    assert asyncio.run(_usage())["finish_reason"] == "length"


@pytest.mark.parametrize("why,words", [("content_filter", "declined"), ("length", "reply length"),
                                       ("", "empty response")])
def test_an_empty_turn_says_which_kind_of_empty(why, words):
    from src.agent_loop import _empty_response_fallback
    text, chunk = _empty_response_fallback("", "", [], why)
    assert words in text and words in chunk


# ── the endpoint test ───────────────────────────────────────────────────────

def test_the_endpoint_test_passes_a_model_that_answers(monkeypatch):
    from routes import model_routes
    seen = []

    def post(url, headers=None, json=None, **_kw):
        seen.append(json)
        if "temperature" in json or "max_tokens" in json and "newlab" not in url:
            why = _kimi(json) or _gpt6(json)
            return httpx.Response(400, json={"error": {"message": why}}, request=httpx.Request("POST", url))
        return httpx.Response(200, json={}, request=httpx.Request("POST", url))
    monkeypatch.setattr(model_routes.paced_http, "post_sync", post)
    for base, model in (("https://api.newlab.example/v1", "newlab-1"),
                        ("https://api.moonshot.ai/v1", "kimi-k3"),
                        ("https://api.openai.com/v1", "gpt-6-luna")):
        assert model_routes._probe_single_model(base, "k", model)["status"] == "ok", model


# ── the window ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("model,window", [
    ("claude-opus-4-6", 1_000_000), ("claude-opus-4-8", 1_000_000), ("claude-sonnet-4-6", 1_000_000),
    ("anthropic/claude-sonnet-4.6", 1_000_000), ("claude-haiku-5-5", 1_000_000),
    ("claude-fable-5-2", 1_000_000), ("us.anthropic.claude-opus-5-v1:0", 1_000_000),
    ("claude-opus-4-5", 200_000), ("claude-sonnet-4-5-20250929", 200_000), ("claude-haiku-4-5", 200_000),
    ("claude-opus-4-20250514", 200_000), ("claude-3-5-haiku-20241022", 200_000),
    ("gpt-5.5", 1_050_000), ("gpt-6.2-sol", 1_050_000), ("gpt-5.4-mini", 400_000), ("gpt-5.2", 400_000),
    ("kimi-k3.1-pro", 1_000_000), ("deepseek-v4-pro", 1_000_000),
])
def test_the_window_is_the_one_its_maker_states(model, window):
    assert model_context._lookup_known(model) == window


def test_anthropic_is_asked_for_a_window_with_the_header_it_reads(monkeypatch):
    """Its list states `max_input_tokens`, and reads `x-api-key`."""
    class Row:
        id, base_url, api_key, endpoint_kind, owner = "e", "https://api.anthropic.com/v1", "k", "auto", None
    monkeypatch.setattr(model_context, "_enabled_endpoint_rows", lambda: [Row])
    monkeypatch.setattr("src.endpoint_resolver.resolve_endpoint_runtime", lambda ep, owner=None: (ep.base_url, "k"))
    monkeypatch.setattr(model_context, "_admin_set_window", lambda *_a: 0)
    asked = {}

    def get(url, headers=None, **_kw):
        asked.update(headers or {})
        ok = (headers or {}).get("x-api-key") == "k"
        return httpx.Response(200 if ok else 401, request=httpx.Request("GET", url), json={
            "data": [{"id": "claude-next-1", "max_input_tokens": 3_000_000, "max_tokens": 128_000}]})
    monkeypatch.setattr(model_context.paced_http, "get_sync", get)
    model_context._context_cache.clear()
    assert model_context.get_context_length_basis(ANTHROPIC, "claude-next-1") == (
        3_000_000, True, model_context.BASIS_REPORTED)
    assert "Authorization" not in asked


def test_copilots_smaller_windows_are_not_raised(monkeypatch):
    monkeypatch.setattr(model_context, "_admin_set_window", lambda *_a: 0)
    model_context._context_cache.clear()
    assert model_context.get_context_length("https://api.githubcopilot.com", "claude-sonnet-4.6") == 200_000


# ── several at once, and what a refusal does not say ────────────────────────


class Slow(Provider):
    """Answers after a moment, as a network does, so calls overlap."""

    async def later(self, request):
        await asyncio.sleep(0.05)
        return self(request)


def _overlapping(monkeypatch, provider):
    monkeypatch.setattr(llm_core, "_client_for",
                        lambda _u: httpx.AsyncClient(transport=httpx.MockTransport(provider.later)))


def _together(*calls):
    async def go():
        return await asyncio.gather(*calls, return_exceptions=True)
    return asyncio.run(go())


def _q(i):
    return [{"role": "user", "content": f"question {i}"}]


def test_calls_already_on_their_way_are_answered_too(monkeypatch):
    """A research step sends several at once; each was refused before any of
    them had taught the rule."""
    _overlapping(monkeypatch, Slow(_kimi))
    assert _together(*[llm_core.llm_call_async(UNKNOWN, "newlab-1", _q(i), temperature=0.3)
                       for i in range(4)]) == ["yes"] * 4

    rules.forget()

    async def stream(i):
        return "".join([c async for c in llm_core.stream_llm(UNKNOWN, "newlab-1", _q(i), temperature=0.3)])
    for got in _together(*[stream(i) for i in range(3)]):
        assert "event: error" not in got and "yes" in got


def test_replies_cut_in_their_reasoning_are_each_asked_again(monkeypatch):
    _overlapping(monkeypatch, Slow(reasons=900))
    assert _together(*[llm_core.llm_call_async(UNKNOWN, "newlab-1", _q(i), max_tokens=20)
                       for i in range(3)]) == ["yes"] * 3


@pytest.mark.parametrize("says", [
    "'max_tokens' is too large: {n}. This model's maximum context length is 8192 tokens "
    "and your request has 50 input tokens ({n} > 8192 - 50).",
    "`max_tokens` must be less than or equal to `8192`, the maximum value for `max_tokens` for this model is less.",
    "The reply length is not acceptable.",
])
@pytest.mark.parametrize("door", ["async", "sync"])
def test_a_server_with_less_room_than_that_still_answers(serve, door, says):
    """Room to reason is a request, not a fact: a small server refuses it, and
    what it can serve is asked for instead, now and from then on."""
    provider = serve(Provider(lambda b: says.format(n=b["max_tokens"]) if (b.get("max_tokens") or 0) > 8192 else None,
                              reasons=300))
    for asked in (1000, 4000):
        llm_core._response_cache.clear()
        assert _ask(door, UNKNOWN, "newlab-1", max_tokens=asked) == "yes"
    llm_core._response_cache.clear()
    _ask(door, UNKNOWN, "newlab-1", max_tokens=20)   # empty at worst, never an error
    before = len(provider.seen)
    llm_core._response_cache.clear()
    assert _ask(door, UNKNOWN, "newlab-1", max_tokens=2000) == "yes"
    assert len(provider.seen) - before == 1, "refused once, not every time"


@pytest.mark.parametrize("model", ["gpt-35-turbo", "gpt-35-turbo-16k", "azure/gpt-35-turbo", "gpt-41", "gpt-41-mini"])
def test_a_version_written_without_its_dot_is_not_a_new_one(model):
    assert not rules.openai_takes_max_completion_tokens(model)
    assert rules.with_reasoning_room("https://x", model, "openai", 200) == 200


def test_a_server_older_than_the_new_length_field(serve):
    serve(Provider(lambda b: "Unrecognized request argument supplied: max_completion_tokens"
                   if "max_completion_tokens" in b else None))
    assert _ask("async", UNKNOWN, "o3-mini", max_tokens=200) == "yes"


def test_a_server_that_takes_neither_length_field_is_not_asked_forever(serve):
    provider = serve(Provider(lambda b: "Unrecognized argument: max_completion_tokens, max_tokens not supported"))
    with pytest.raises(Exception):
        _ask("async", UNKNOWN, "o3-mini", max_tokens=200)
    assert len(provider.seen) <= 6


def _learn(text, **payload):
    rules.forget()
    payload = payload or {"temperature": 0.3, "top_p": 0.9, "max_tokens": 100}
    return rules.learn_from_refusal("https://x", "m", 400, text, payload), set(rules.learned("https://x", "m"))


def test_a_refusal_about_something_else_that_reads_the_request_back():
    for text in ('{"error":"tools are not supported by this model","request":{"model":"m","temperature":0.3,"top_p":0.9}}',
                 "This model does not support image input. (params: temperature=0.3, top_p=0.9)"):
        assert _learn(text) == (False, set())
    assert _learn("newlab does not support parameters: {'temperature': 0.3}, for model=m")[1] == {"temperature"}


def test_either_or_leaves_one():
    assert _learn("`temperature` and `top_p` cannot both be specified for this model.")[1] == {"top_p"}


def test_a_refusal_that_hangs_on_the_request_is_not_held_against_the_model(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(rules.time, "monotonic", lambda: now[0])
    assert _learn("`temperature` may only be set to 1 when thinking is enabled.")[1] == {"temperature"}
    now[0] += rules.CONDITIONAL_FOR_S + 1
    assert not rules.learned("https://x", "m")
    assert _learn("`temperature` is deprecated for this model.")[1] == {"temperature"}
    now[0] += rules.CONDITIONAL_FOR_S + 1
    assert rules.learned("https://x", "m")
    now[0] += rules.LEARNED_FOR_S   # another model may stand there by now
    assert not rules.learned("https://x", "m")


@pytest.mark.parametrize("model,fixed", [("kimi-k2.5-0127", True), ("kimi-k2.6-0301-preview", True),
                                         ("kimi-k2-0905-preview", False), ("kimi-k2.50", False)])
def test_a_dated_kimi(model, fixed):
    assert rules.kimi_fixes_sampling(model) is fixed
