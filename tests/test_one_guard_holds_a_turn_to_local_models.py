# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2401`. One answer to "does this leave the house", and one guard that holds
a turn to local models on every road it takes to one.

**Measured on the tree before this row:** an Apollo space pinned to local
models checked the chat's own model and nothing else. With the chat on a local
model and a cloud fallback switched on, a refusal fell through to the cloud
model; the chat's title and memories went to a cloud Background Tasks model;
a picture's prompt went to a cloud image model; the message was embedded by a
cloud embedder to recall memory. Each of those carried the person's words out
of a space they had said keeps to this server.

Now the pin is the turn's route guard (`src/route_locality.py`). The three
`llm_core` entry points, picture generation and editing, and embeddings refuse
a cloud endpoint under it before anything is sent; the fallback list and the
side-job resolver leave such endpoints out, so they are never tried. And the
answer is one function, `locality`, which fails closed: Apollo's budget asks it.

Driven (`Law 20`): the real entry points, resolver, fallback lists, embedding
client and image maker, with no network: a refusal happens before any request.
"""
from __future__ import annotations

import asyncio

import pytest

from src import route_locality
from src.route_locality import CLOUD, LOCAL, RouteGuard, RouteRefused, locality

CLOUD_URL = "https://api.example.com/v1"
LOCAL_URL = "http://127.0.0.1:1234/v1"
PIN = RouteGuard(local_only=True, sentence="“Health” keeps to local models.")


@pytest.fixture(autouse=True)
def _no_configured_kinds(monkeypatch):
    from src import model_context
    monkeypatch.setattr(model_context, "_configured_endpoint_kind", lambda url: None)


# ── the one answer ──────────────────────────────────────────────────────────

@pytest.mark.parametrize(("url", "where"), [
    (LOCAL_URL, LOCAL),
    ("http://10.0.0.5:8080/v1", LOCAL),
    ("http://100.64.0.1:11434/v1", LOCAL),
    ("http://host.docker.internal:1234/v1", LOCAL),
    (CLOUD_URL, CLOUD),
    ("http://lmstudio:1234/v1", CLOUD),     # a name we cannot place: the cautious side
    ("", CLOUD),
    ("not a url", CLOUD),
])
def test_an_endpoint_is_local_only_when_it_is_known_to_be(url, where):
    assert locality(url) == where


def test_an_admin_marking_an_endpoint_local_or_api_is_the_answer(monkeypatch):
    from src import model_context
    monkeypatch.setattr(model_context, "_configured_endpoint_kind",
                        lambda url: "local" if "gpu-box" in url else "api")
    assert locality("http://gpu-box.example.com/v1") == LOCAL
    assert locality(LOCAL_URL) == CLOUD


def test_apollos_budget_asks_the_same_question():
    from src.apollo.budget import billed
    for url in (LOCAL_URL, CLOUD_URL, "http://lmstudio:1234/v1", "http://10.0.0.5/v1"):
        assert billed(url) is (locality(url) == CLOUD), url


# ── the guard, on every road ────────────────────────────────────────────────

def test_without_a_guard_nothing_is_refused():
    assert route_locality.allowed(CLOUD_URL)
    route_locality.check_route(CLOUD_URL)


def _refused(call):
    with route_locality.guard_scope(PIN):
        with pytest.raises(RouteRefused) as caught:
            call()
    return str(caught.value)


def test_the_three_model_doors_refuse_a_cloud_model_under_the_guard():
    from src import llm_core
    msgs = [{"role": "user", "content": "my diagnosis"}]

    assert _refused(lambda: llm_core.llm_call(CLOUD_URL, "m", msgs)) == PIN.sentence
    assert _refused(lambda: asyncio.run(llm_core.llm_call_async(CLOUD_URL, "m", msgs))) == PIN.sentence

    async def stream():
        return [c async for c in llm_core.stream_llm(CLOUD_URL, "m", msgs)]
    assert _refused(lambda: asyncio.run(stream())) == PIN.sentence


def test_an_embedding_of_the_message_is_not_sent_to_a_cloud_embedder():
    from src.embeddings import EmbeddingClient
    client = EmbeddingClient(url=CLOUD_URL + "/embeddings", model="e")
    assert _refused(lambda: client.encode(["my diagnosis"])) == PIN.sentence


def test_a_pictures_prompt_is_not_sent_to_a_cloud_image_model(monkeypatch):
    from src import ai_interaction
    monkeypatch.setattr(ai_interaction, "_resolve_model",
                        lambda *a, **k: (CLOUD_URL + "/chat/completions", "gpt-image-1", {}))
    with route_locality.guard_scope(PIN):
        result = asyncio.run(ai_interaction.do_generate_image(
            "an x-ray of my knee\ngpt-image-1", owner="alice"))
    assert result.get("error") == PIN.sentence


def test_a_cloud_fallback_is_never_tried_and_the_lists_stay_parallel(monkeypatch):
    from src import foreground_model_routing as routing
    policy = routing.ForegroundModelPolicy(
        enabled=True,
        fallback_candidates=((CLOUD_URL, "big", {}), ("http://10.0.0.5/v1", "small", {})),
        fallback_descriptors=({"endpoint_id": "cloud"}, {"endpoint_id": "lan"}),
    )
    monkeypatch.setattr(routing, "resolve_route_descriptor",
                        lambda *a, **k: {"endpoint_id": "primary"})
    open_list = routing.build_foreground_model_candidates(LOCAL_URL, "m", owner="alice", policy=policy)
    assert [c[1] for c in open_list] == ["m", "big", "small"], "control: no guard, every fallback"
    with route_locality.guard_scope(PIN):
        cands = routing.build_foreground_model_candidates(LOCAL_URL, "m", owner="alice", policy=policy)
        descs = routing.build_foreground_route_descriptors(LOCAL_URL, "m", owner="alice", policy=policy)
    assert [c[1] for c in cands] == ["m", "small"]
    assert [d["endpoint_id"] for d in descs] == ["primary", "lan"]


def test_a_side_job_passes_over_a_cloud_background_model(monkeypatch):
    from src import task_endpoint
    rows = {"task": (CLOUD_URL, "cloud-task", {}), "utility": ("http://10.0.0.5/v1", "lan-util", {})}
    monkeypatch.setattr(task_endpoint, "resolve_endpoint", lambda prefix, *a, **k: rows[prefix])
    assert task_endpoint.resolve_side_job_endpoint(LOCAL_URL, "chat")[1] == "cloud-task", "control"
    with route_locality.guard_scope(PIN):
        assert task_endpoint.resolve_side_job_endpoint(LOCAL_URL, "chat")[1] == "lan-util"
        rows["utility"] = (CLOUD_URL, "cloud-util", {})
        assert task_endpoint.resolve_side_job_endpoint(LOCAL_URL, "chat")[1] == "chat"


def test_a_pinned_space_is_the_guard_with_its_own_sentence():
    from src.apollo import spaces
    assert spaces.route_guard_for(None) is None
    guard = spaces.route_guard_for("Clinic")
    assert guard.local_only and guard.sentence == spaces.LOCAL_ONLY.format(name="Clinic")


def test_guards_only_ever_tighten():
    loose = RouteGuard(local_only=False, sentence="")
    with route_locality.guard_scope(PIN):
        with route_locality.guard_scope(loose):
            assert not route_locality.allowed(CLOUD_URL)
        with route_locality.guard_scope(None):
            assert not route_locality.allowed(CLOUD_URL)
    assert route_locality.allowed(CLOUD_URL)
