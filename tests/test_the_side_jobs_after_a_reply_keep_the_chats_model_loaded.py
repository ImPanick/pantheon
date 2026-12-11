# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2517` — the jobs a reply sets off (its title, the next-step suggestion,
the tag pass, memory, skills) never make a one-GPU model server swap out the
model the person is chatting with.

**What was wrong** (the owner, 2026-12-11: *"all the 'suggestion' and
self-driving mechanisms for the platform.. The 'Tab enter' text suggestions for
the next steps or responses imposed, self chat naming, etc.. It all has to work
again."*). Since `B2136` the jobs beside a reply run on the Background Tasks
model (else Utility), and since `B2510` every local call first makes room for
its model. On LM Studio with one GPU (the owner's: a 24 GB card, Pantheon in
Docker, so the room is unknown) the side-job model is seldom loaded beside the
chat's, so each job unloaded the chat's model to load its own:

  * a new chat's **title** took the GPU first, and the **next-step
    suggestion**, which is asked of the chat's own model, waited behind it and
    then behind the chat's model loading again. Measured here with a 3 s load:
    the suggestion came at 6.7 s instead of 0.4 s, after two loads; at the tens
    of seconds a 27B model takes to load, it came after the person had started
    typing, which puts it away, or not at all (its call allows 60 s);
  * the **tag pass** on the second turn (and memory and skills, every fourth)
    left the small model loaded, so the person's next message waited for their
    own model to load again, and any of these jobs still loading when the
    person sent was cancelled and not tried again for four turns.

`B2516` (PR 246) kept the title off a swap. This is the same rule for every
side job, in one place: `side_job_endpoint_for_turn`. On the chat's own local
server, a side-job model that is not loaded while the chat's is gives way to
the chat's own model. A side-job model already loaded, on another server or
in the cloud is still used, and a chat whose own model is in the cloud keeps
sending its side jobs to the side-job model.

The model server is a stand-in LM Studio 0.4 (`tests/helpers/lmstudio_stand_in.py`):
one model fits, loading another evicts it, one request at a time. Pantheon's
model calls (`llm_core`, its local slot and `model_swap`) run for real.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from tests.helpers.lmstudio_stand_in import LMStudio
from test_the_model_keeps_a_chats_tags_and_recall_follows_them import world  # noqa: F401  (fixture)

CHAT_MODEL, SIDE_MODEL = "qwen3.6-27b", "qwen3-4b"
GB = 2 ** 30
SUGGESTION = "Make me a planting calendar for April."


def _answer(model, messages):
    system = str(messages[0].get("content") or "")
    if "short title" in system:
        return "Spring Garden Plan"
    if "next message a person" in system:
        return SUGGESTION
    return '{"ops": [{"op": "add", "slug": "garden", "reason": "the chat is about it"}]}'


@pytest.fixture()
def gpu(monkeypatch):
    """The owner's machine: one GPU holding the chat's model, a small
    Background Tasks model set, Pantheon in a container (room unknown)."""
    lm = LMStudio({CHAT_MODEL: 18 * GB, SIDE_MODEL: 3 * GB}, loaded=CHAT_MODEL,
                  load_s=1.0, gen_s=0.05, answer=_answer)
    base = lm.start()
    url = base + "/v1/chat/completions"
    import src.model_swap as model_swap
    import src.task_endpoint as task_endpoint
    monkeypatch.setattr(model_swap, "room", lambda u: (None, "unknown"))
    model_swap.forget(url)

    def settings(prefix, *a, owner=None, **kw):
        return (url, SIDE_MODEL, {}) if prefix == "task" else (None, None, None)

    monkeypatch.setattr(task_endpoint, "resolve_endpoint", settings)
    yield SimpleNamespace(lm=lm, url=url, base=base)
    lm.stop()
    model_swap.forget(url)


def _sess(url, sid="s1", name="New chat"):
    return SimpleNamespace(
        id=sid, name=name, owner="alice", endpoint_url=url, model=CHAT_MODEL, headers={},
        history=[SimpleNamespace(role="user", content="plan a spring garden"),
                 SimpleNamespace(role="assistant", content="Start with peas and lettuce."),
                 SimpleNamespace(role="user", content="and the beds?"),
                 SimpleNamespace(role="assistant", content="Two raised beds, north to south.")])


async def _next_step(url, history):
    """What `POST /api/chat/next-step` asks, 50 ms after the reply ends (the
    page's `_afterReply`), as a request of the person's."""
    from src import interactive_gate, next_step
    from src.llm_core import llm_call_async
    from routes.chat_routes import NEXT_STEP_MAX_TOKENS

    await asyncio.sleep(0.05)
    async with interactive_gate.track_interactive_request("/api/chat/next-step", "POST"):
        answer = await llm_call_async(url, CHAT_MODEL, next_step.build_messages(history),
                                      temperature=0.4, max_tokens=NEXT_STEP_MAX_TOKENS,
                                      timeout=60, max_retries=1, thinking=False)
    return next_step.clean(answer)


# ── a new chat's first reply: its title and the next step ────────────────────

def test_the_next_step_is_offered_at_once_and_the_title_does_not_swap_the_model(gpu):
    from routes.chat_helpers import auto_name_session

    named = []
    manager = SimpleNamespace(update_session_name=lambda sid, n: named.append(n))
    sess = _sess(gpu.url)

    async def after_the_reply():
        title = asyncio.create_task(auto_name_session(manager, sess))
        offered = await _next_step(gpu.url, sess.history)
        await title
        return offered

    offered = asyncio.run(after_the_reply())
    assert offered == SUGGESTION
    assert named == ["Spring Garden Plan"]
    assert gpu.lm.loads == [], f"the chat's model was swapped out: {gpu.lm.calls}"
    assert gpu.lm.loaded == CHAT_MODEL
    suggestion = next(c for c in gpu.lm.calls if "next message" in c["system"])
    assert suggestion["ended"] < 1.0, gpu.lm.calls   # no load in front of it


# ── the second reply: the tag pass ───────────────────────────────────────────

def test_the_tag_pass_leaves_the_chats_model_loaded_for_the_next_message(gpu, world):  # noqa: F811
    from routes.chat_helpers import _run_extraction_jobs_sequentially

    sid = world.ids["work"]
    sess = _sess(gpu.url, sid=sid, name="Q3 budget")
    done = {}

    async def tags():
        done["tags"] = await world.ch.auto_tag_session(sess, None, owner="alice")

    asyncio.run(_run_extraction_jobs_sequentially(sid, [("tags", tags())]))
    assert [op["slug"] for op in done["tags"]["applied"]] == ["garden"]
    assert gpu.lm.loads == [], f"the tag pass swapped the chat's model out: {gpu.lm.calls}"
    assert gpu.lm.loaded == CHAT_MODEL
    assert [c["model"] for c in gpu.lm.calls] == [CHAT_MODEL]


# ── the one rule, and where it does not apply ────────────────────────────────

def test_every_side_job_asks_the_one_rule():
    """Title, tags, memory, skills and label memory all pick their model
    through `side_job_endpoint_for_turn`, so none of them swaps the chat's
    model out on its own."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    helpers = (root / "routes" / "chat_helpers.py").read_text(encoding="utf-8")
    label_memory = (root / "src" / "label_memory.py").read_text(encoding="utf-8")
    assert "resolve_side_job_endpoint" not in helpers + label_memory
    assert helpers.count("side_job_endpoint_for_turn(") + helpers.count("side_job_endpoint_for_turn,") >= 3
    assert "side_job_models" in helpers           # the title, which falls back in order
    assert "side_job_endpoint_for_turn" in label_memory


def test_a_side_job_model_already_loaded_beside_the_chats_is_still_used(gpu):
    from src.task_endpoint import side_job_endpoint_for_turn

    gpu.lm.loaded = SIDE_MODEL   # the server holds it; the chat's is the one to load
    assert side_job_endpoint_for_turn(gpu.url, CHAT_MODEL, {})[1] == SIDE_MODEL


def test_a_side_job_model_on_another_server_or_in_the_cloud_is_still_used(gpu, monkeypatch):
    import src.task_endpoint as task_endpoint
    from src.task_endpoint import side_job_endpoint_for_turn

    for elsewhere in ("http://127.0.0.2:1234/v1/chat/completions",
                      "https://api.example.com/v1/chat/completions"):
        monkeypatch.setattr(task_endpoint, "resolve_endpoint",
                            lambda prefix, *a, owner=None, _u=elsewhere, **kw:
                            (_u, SIDE_MODEL, {}) if prefix == "task" else (None, None, None))
        assert side_job_endpoint_for_turn(gpu.url, CHAT_MODEL, {})[:2] == (elsewhere, SIDE_MODEL)


def test_a_chat_in_the_cloud_still_sends_its_side_jobs_to_the_side_job_model(gpu):
    from src.task_endpoint import side_job_endpoint_for_turn

    cloud = "https://api.example.com/v1/chat/completions"
    gpu.lm.loaded = ""
    assert side_job_endpoint_for_turn(cloud, "gpt-big", {})[:2] == (gpu.url, SIDE_MODEL)
