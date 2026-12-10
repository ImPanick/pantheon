# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2510`. Smart model loading: before a local model loads, the model server
makes room for it, and a hand-off says whether the model before it unloads.

The owner, 2026-12-10: *"Can it pass on that the current model may need to be
unloaded for the next model to load? Depending on system limitations"*, for
Apollo, the Code IDE and Boards.

Driven: `src/model_swap.py` against a recorded model server (LM Studio's
native list and unload, Ollama's `ps`, `tags` and `keep_alive: 0`), with the
room set through the real setting. Then the one door every local call passes
(`llm_core._local_model_slot`), the retry after a refused load, Apollo's goal
line, the IDE's route, and the settings' own checks.
"""
from __future__ import annotations

import asyncio
import types

import pytest

from src import llm_core as core
from src import model_swap as S

LMS = "http://127.0.0.1:1234/v1/chat/completions"
OLL = "http://127.0.0.1:11434/v1/chat/completions"
GB = S.GB


class _Reply:
    def __init__(self, status, payload):
        self.status_code = status
        self.is_success = status < 300
        self._payload = payload

    def json(self):
        return self._payload


class Server:
    """What a model server answers, and what it was asked to unload."""

    def __init__(self, gets=None):
        self.gets = dict(gets or {})
        self.posts = []

    def get_sync(self, url, **_):
        if url in self.gets:
            return _Reply(200, self.gets[url])
        return _Reply(404, {})

    def post_sync(self, url, json=None, **_):
        self.posts.append((url, json))
        return _Reply(200, {})


def _lms(loaded, sizes, *, embedding=()):
    models = []
    for key, size in sizes.items():
        models.append({
            "key": key, "type": "embedding" if key in embedding else "llm",
            "size_bytes": size,
            "loaded_instances": [{"id": f"{key}#1", "config": {}}] if key in loaded else [],
        })
    return {"http://127.0.0.1:1234/api/v1/models": {"models": models}}


@pytest.fixture
def server(monkeypatch):
    from src import paced_http
    srv = Server()
    monkeypatch.setattr(paced_http, "get_sync", srv.get_sync)
    monkeypatch.setattr(paced_http, "post_sync", srv.post_sync)
    monkeypatch.setattr(S, "_views", {})
    monkeypatch.setattr(S, "_last_used", {})
    monkeypatch.setattr(S, "_auth", lambda url: None)
    return srv


@pytest.fixture
def settings(monkeypatch):
    stored = {"model_swap_unload": True, "model_swap_memory_gb": None}
    from src import settings as st
    monkeypatch.setattr(st, "get_setting", lambda key, default=None: stored.get(key, default))
    return stored


# ── the decision ────────────────────────────────────────────────────────────

def test_two_models_that_fit_stay_loaded(server, settings):
    settings["model_swap_memory_gb"] = 24
    server.gets.update(_lms({"google/gemma-3-12b"}, {"google/gemma-3-12b": 8 * GB,
                                                      "qwen/qwen3-vl-8b": 6 * GB}))
    p = S.plan(LMS, "qwen/qwen3-vl-8b")
    assert (p["action"], p["why"], p["unload"], p["say"]) == ("none", "fits_beside", [], "")
    assert (p["room_gb"], p["basis"]) == (24.0, "set")


def test_a_model_too_big_beside_the_other_unloads_it_first(server, settings):
    settings["model_swap_memory_gb"] = 24
    server.gets.update(_lms({"google/gemma-3-27b"}, {"google/gemma-3-27b": 16 * GB,
                                                      "qwen/qwen3-vl-30b": 14 * GB}))
    p = S.plan(LMS, "qwen/qwen3-vl-30b")
    assert (p["action"], p["why"], p["by"], p["unload"]) == (
        "unload", "too_big_beside", "pantheon", ["google/gemma-3-27b"])
    assert p["say"] == ("gemma-3-27b unloads first so qwen3-vl-30b has room: "
                        "the two don't fit in the 24.0 GB LM Studio may use.")


def test_the_model_used_longest_ago_goes_first_and_an_embedding_model_last(server, settings):
    settings["model_swap_memory_gb"] = 24
    server.gets.update(_lms({"a/old", "a/new", "a/embed"},
                            {"a/old": 6 * GB, "a/new": 6 * GB, "a/embed": 1 * GB, "a/next": 9 * GB},
                            embedding={"a/embed"}))
    S.touch(LMS, "a/old")
    S.touch(LMS, "a/new")
    p = S.plan(LMS, "a/next")
    # 7.2 + 7.2 + 1.2 + 10.8 = 26.4 > 24: one has to go, and it is the older.
    assert p["unload"] == ["a/old"]


def test_with_the_room_unknown_nothing_unloads_ahead_of_time(server, settings, monkeypatch):
    monkeypatch.setattr(S, "room", lambda url: (None, "unknown"))
    server.gets.update(_lms({"google/gemma-3-27b"}, {"google/gemma-3-27b": 16 * GB,
                                                      "qwen/qwen3-vl-30b": 14 * GB}))
    p = S.plan(LMS, "qwen/qwen3-vl-30b")
    assert (p["action"], p["why"], p["unload"]) == ("unload_if_refused", "room_unknown",
                                                    ["google/gemma-3-27b"])
    assert p["say"] == ("qwen3-vl-30b may not fit beside gemma-3-27b: Pantheon can't see how much "
                        "memory LM Studio may use (Settings, AI, Model hand-offs). If LM Studio "
                        "won't load it, Pantheon unloads gemma-3-27b and tries again.")


def test_a_refused_load_unloads_the_others_whatever_the_room(server, settings, monkeypatch):
    monkeypatch.setattr(S, "room", lambda url: (None, "unknown"))
    server.gets.update(_lms({"google/gemma-3-27b", "nomic/embed"},
                            {"google/gemma-3-27b": 16 * GB, "nomic/embed": GB, "qwen/vl": 14 * GB},
                            embedding={"nomic/embed"}))
    p = S.plan(LMS, "qwen/vl", refused=True)
    assert (p["action"], p["why"], p["unload"]) == ("unload", "server_refused", ["google/gemma-3-27b"])
    assert p["say"] == "gemma-3-27b unloads first so vl has room: LM Studio couldn't load it beside it."


def test_nothing_to_say_when_the_model_is_loaded_alone_or_in_the_cloud(server, settings):
    server.gets.update(_lms({"a/m"}, {"a/m": GB, "a/n": GB}))
    assert S.plan(LMS, "a/m")["why"] == "already_loaded"
    S.forget(LMS)
    server.gets.update(_lms(set(), {"a/m": GB}))
    assert S.plan(LMS, "a/m")["why"] == "nothing_else_loaded"
    cloud = S.plan("https://api.openai.com/v1/chat/completions", "gpt-5")
    assert (cloud["action"], cloud["why"], cloud["say"]) == ("none", "not_local", "")
    assert all("openai" not in url for url in server.gets)


def test_lm_studio_before_0_4_cannot_unload_so_the_person_is_told(server, settings, monkeypatch):
    monkeypatch.setattr(S, "room", lambda url: (None, "unknown"))
    server.gets["http://127.0.0.1:1234/api/v0/models"] = {"data": [
        {"id": "google/gemma-3-27b", "type": "llm", "state": "loaded"},
        {"id": "qwen/vl", "type": "vlm", "state": "not-loaded"}]}
    p = S.plan(LMS, "qwen/vl", refused=True)
    assert (p["by"], p["unload"]) == ("person", ["google/gemma-3-27b"])
    assert p["say"] == ("gemma-3-27b has to be unloaded in LM Studio before vl loads: "
                        "LM Studio couldn't load it beside it.")
    assert S.may_make_room(LMS, "qwen/vl") is False


def test_the_room_is_measured_on_this_machine_and_not_inside_a_container(monkeypatch, settings):
    import services.hwfit.hardware as hw
    monkeypatch.setattr(hw, "detect_system", lambda: {"has_gpu": True, "gpu_vram_gb": 24,
                                                       "total_ram_gb": 64})
    assert S.room(LMS) == (int(24 * S.MEASURED_SHARE * GB), "measured")
    monkeypatch.setattr(hw, "detect_system", lambda: {"has_gpu": True, "gpu_vram_gb": 24,
                                                       "containerized": True})
    assert S.room(LMS) == (None, "unknown")
    assert S.room("http://192.168.1.20:1234/v1") == (None, "unknown")
    settings["model_swap_memory_gb"] = 20
    assert S.room("http://192.168.1.20:1234/v1") == (20 * GB, "set")


# ── acting ──────────────────────────────────────────────────────────────────

def test_lm_studio_is_asked_to_unload_each_instance(server, settings):
    settings["model_swap_memory_gb"] = 24
    server.gets.update(_lms({"google/gemma-3-27b"}, {"google/gemma-3-27b": 16 * GB,
                                                      "qwen/vl": 14 * GB}))
    done = S.make_room(LMS, "qwen/vl")
    assert done["unloaded"] == ["google/gemma-3-27b"]
    assert server.posts == [("http://127.0.0.1:1234/api/v1/models/unload",
                             {"instance_id": "google/gemma-3-27b#1"})]


def test_ollama_is_asked_to_unload_with_keep_alive_zero(server, settings):
    settings["model_swap_memory_gb"] = 24
    server.gets.update({
        "http://127.0.0.1:11434/api/ps": {"models": [{"name": "gemma3:27b", "size": 20 * GB}]},
        "http://127.0.0.1:11434/api/tags": {"models": [{"name": "gemma3:27b", "size": 17 * GB},
                                                       {"name": "qwen2.5vl:7b", "size": 6 * GB}]},
    })
    done = S.make_room(OLL, "qwen2.5vl:7b")
    assert (done["server"], done["unloaded"]) == ("Ollama", ["gemma3:27b"])
    assert server.posts == [("http://127.0.0.1:11434/api/generate",
                             {"model": "gemma3:27b", "keep_alive": 0})]


def test_switched_off_nothing_is_unloaded(server, settings):
    settings.update(model_swap_unload=False, model_swap_memory_gb=24)
    server.gets.update(_lms({"a/big"}, {"a/big": 16 * GB, "a/next": 14 * GB}))
    assert S.make_room(LMS, "a/next") is None
    assert S.may_make_room(LMS, "a/next") is False
    assert server.posts == []
    # The sentence is still there for whoever picks the model.
    assert S.plan(LMS, "a/next")["action"] == "unload"


# ── the one door ────────────────────────────────────────────────────────────

def test_every_local_call_makes_room_inside_the_gate(monkeypatch):
    seen = []
    monkeypatch.setattr(core, "is_local_endpoint", lambda url: True)
    monkeypatch.setattr(core, "_local_model_gate_enabled", lambda: True)

    def make_room(url, model, *, refused=False):
        # Inside the gate: the slot is held for this call.
        seen.append((url, model, refused, core._LOCAL_MODEL_LOCK.locked(),
                     core._LOCAL_MODEL_CURRENT.get("model")))
        return {"unloaded": []}

    monkeypatch.setattr(S, "make_room", make_room)

    async def go():
        async with core._local_model_slot(LMS, "qwen/vl", "foreground"):
            return True

    assert asyncio.run(go()) is True
    assert seen == [(LMS, "qwen/vl", False, True, "qwen/vl")]


def test_a_failure_to_make_room_never_stops_the_call(monkeypatch):
    monkeypatch.setattr(core, "is_local_endpoint", lambda url: True)
    monkeypatch.setattr(core, "_local_model_gate_enabled", lambda: True)
    monkeypatch.setattr(S, "make_room", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))

    async def go():
        async with core._local_model_slot(LMS, "m", "foreground"):
            return "ran"

    assert asyncio.run(go()) == "ran"


def test_a_refused_model_is_tried_again_once_the_others_can_unload(monkeypatch):
    monkeypatch.setattr(core, "_unloadable", {})
    assert core._note_unloadable(LMS, "qwen/vl", 400, 'Failed to load model "qwen/vl"') is True
    monkeypatch.setattr(S, "may_make_room", lambda url, model: False)
    assert core._skip_unloadable(LMS, "qwen/vl")          # nothing to unload: skipped
    monkeypatch.setattr(S, "may_make_room", lambda url, model: True)
    assert core._skip_unloadable(LMS, "qwen/vl") is None  # tried, after unloading

    asked = []
    monkeypatch.setattr(S, "make_room", lambda url, model, *, refused=False:
                        asked.append(refused) or {"unloaded": ["google/gemma-3-27b"]})
    asyncio.run(core._make_room(LMS, "qwen/vl"))
    assert asked == [True]
    assert core._unloadable_reason(LMS, "qwen/vl") is None


# ── what is passed on ───────────────────────────────────────────────────────

def test_apollos_goal_line_carries_the_sentence(monkeypatch):
    from src.apollo import runs
    monkeypatch.setattr(S, "plan", lambda url, model: {"say": "gemma unloads first so qwen has room."})
    assert runs.swap_line(LMS, "qwen") == "gemma unloads first so qwen has room."
    assert runs.swap_line(None, "qwen") == ""
    monkeypatch.setattr(S, "plan", lambda url, model: 1 / 0)
    assert runs.swap_line(LMS, "qwen") == ""


def _room_endpoint():
    import routes.chat_routes as CR
    router = CR.setup_chat_routes(*(types.SimpleNamespace() for _ in range(6)))
    return next(r.endpoint for r in router.routes if r.path == "/api/chat/model-room")


def test_the_ide_route_asks_only_a_registered_endpoint_and_never_says_its_address(monkeypatch):
    import routes.chat_routes as CR
    asked, owners = [], []
    monkeypatch.setattr(S, "plan", lambda url, model: asked.append((url, model)) or {
        "action": "unload", "why": "too_big_beside", "by": "pantheon", "server": "LM Studio",
        "unload": ["g"], "need_gb": 16.8, "room_gb": 24.0, "basis": "set",
        "say": "g unloads first so q has room.", "loaded": [{"model": "g"}], "model": "q"})

    def registered(eid, url, *, owner=None):
        owners.append(owner)
        return (LMS, {}) if eid == "lms" else None

    monkeypatch.setattr(CR, "_selected_registered_endpoint", registered)
    endpoint = _room_endpoint()
    request = types.SimpleNamespace(state=types.SimpleNamespace(current_user="alice"), headers={})
    got = asyncio.run(endpoint(request, model="q", endpoint_id="lms", endpoint_url=""))
    assert got == {"action": "unload", "why": "too_big_beside", "by": "pantheon",
                   "server": "LM Studio", "unload": ["g"], "need_gb": 16.8, "room_gb": 24.0,
                   "basis": "set", "say": "g unloads first so q has room."}
    nobody = asyncio.run(endpoint(request, model="q", endpoint_id="",
                                  endpoint_url="http://10.0.0.9:1234/v1"))
    assert nobody == {"action": "none", "say": ""}
    assert asked == [(LMS, "q")]
    assert owners == ["alice", "alice"]


# ── the settings ────────────────────────────────────────────────────────────

from tests.test_the_workstation_is_admin_controlled import (  # noqa: E402,F401  (fixtures)
    ADMIN, PLAIN, app, as_user, auth, datadir, stored,
)


def test_an_admin_switches_unloading_off_and_a_non_bool_is_refused(app):
    admin = as_user(app, ADMIN)
    assert stored("model_swap_unload") is True and stored("model_swap_memory_gb") is None
    r = admin.post("/api/auth/settings", json={"model_swap_unload": "no"})
    assert r.status_code == 400 and r.json()["detail"] == "model_swap_unload must be true or false"
    assert stored("model_swap_unload") is True
    assert admin.post("/api/auth/settings", json={"model_swap_unload": False}).status_code == 200
    assert stored("model_swap_unload") is False
    assert as_user(app, PLAIN).post("/api/auth/settings",
                                    json={"model_swap_unload": True}).status_code == 403
    assert stored("model_swap_unload") is False


@pytest.mark.parametrize("sent,kept", [(0, 1), (24, 24), (9000, 4096), (None, None)])
def test_the_memory_is_kept_inside_its_range_and_blank_means_measure(app, sent, kept):
    admin = as_user(app, ADMIN)
    assert admin.post("/api/auth/settings", json={"model_swap_memory_gb": 12}).status_code == 200
    r = admin.post("/api/auth/settings", json={"model_swap_memory_gb": sent})
    assert r.status_code == 200, r.text
    assert stored("model_swap_memory_gb") == kept
