# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2400`. A turn's gates each read the flag they mean.

Nobody mode was one boolean (`keeps_nothing`) that about thirty gates read,
each for its own reason: keep the transcript, recall memory, learn a skill,
fire a webhook, cache speech. A labeled chat needs most of Nobody's "shares
nothing" with the opposite of its "keeps nothing" (its history is kept,
sealed), which one boolean cannot say. So the turn carries a `TurnPolicy`
(`src/nobody_mode.py`): Nobody is the policy with every flag off, an ordinary
chat every flag on, and each gate asks its own flag.

**Measured on the tree before this row:** there was no policy to ask, and a
gate given `incognito=False` inside a stricter scope shipped the skills index,
recalled memory and fired webhooks as for an open chat.

Driven (`Law 20`): the real gates — `skills_may_ship`, `run_post_response_tasks`,
the speech cache, the event log — under each policy.
"""
from __future__ import annotations

import asyncio
from dataclasses import fields
from types import SimpleNamespace

import pytest

from src import nobody_mode
from src.nobody_mode import KEEPS_NOTHING, KEPT_APART, OPEN, TurnPolicy


def test_nobody_is_every_flag_off_and_an_open_chat_every_flag_on():
    names = [f.name for f in fields(TurnPolicy)]
    assert all(getattr(OPEN, n) for n in names if n != "seals_history")
    assert not any(getattr(KEEPS_NOTHING, n) for n in names)


def test_a_labeled_chat_keeps_its_history_sealed_and_shares_nothing():
    assert KEPT_APART.keeps_history and KEPT_APART.seals_history
    for shared in ("shared_memory_read", "shared_memory_write", "skill_learning", "rag",
                   "style_profile", "webhooks", "gallery", "library", "tts_cache",
                   "vision_cache", "cross_chat_tools", "log_user_text"):
        assert not getattr(KEPT_APART, shared), shared


def test_two_scopes_never_loosen_each_other():
    with nobody_mode.turn_scope(True):
        assert nobody_mode.keeps_nothing()
        with nobody_mode.turn_scope(False):
            assert nobody_mode.keeps_nothing(), "an inner open scope undid Nobody"
        with nobody_mode.turn_scope(KEPT_APART):
            both = nobody_mode.current_policy()
            assert not both.keeps_history and both.seals_history
            assert not any(getattr(both, f.name) for f in fields(TurnPolicy)
                           if f.name != "seals_history")
    with nobody_mode.turn_scope(KEPT_APART):
        assert not nobody_mode.keeps_nothing(), "a labeled chat keeps its history"
        assert not nobody_mode.policy_of(True).keeps_history
        assert nobody_mode.current_policy().seals_history
    assert nobody_mode.current_policy() == OPEN


def test_a_chat_named_for_nobody_keeps_nothing_whatever_the_client_sends():
    assert nobody_mode.session_policy(SimpleNamespace(name="Nobody")) == KEEPS_NOTHING
    assert nobody_mode.session_policy(SimpleNamespace(name="Incognito")) == KEEPS_NOTHING
    assert nobody_mode.session_policy(SimpleNamespace(name="Trip plans")) == OPEN


# ── the gates, under each policy ────────────────────────────────────────────

def _ships(policy):
    from routes.chat_helpers import skills_may_ship
    with nobody_mode.turn_scope(policy):
        return skills_may_ship(incognito=False, uprefs={}, allow_tool_preprocessing=True,
                               casual_low_signal=False)


def test_the_skills_index_asks_the_turns_policy():
    assert _ships(OPEN)
    assert not _ships(KEPT_APART), "a labeled chat was handed the shared skills"
    assert not _ships(KEEPS_NOTHING)


class _Hook:
    def __init__(self):
        self.fired = []

    def fire_and_forget(self, event, payload, **kw):
        self.fired.append(event)


def _post_turn(monkeypatch, policy):
    import routes.chat_helpers as chat_helpers

    spawned = []
    monkeypatch.setattr(chat_helpers, "_spawn_bg", lambda coro, **_: (spawned.append(coro), coro.close()))
    monkeypatch.setattr(chat_helpers, "needs_auto_name", lambda name: False)
    hook = _Hook()
    sess = SimpleNamespace(history=[object()] * 4, endpoint_url="http://127.0.0.1:1/v1",
                           model="m", headers={}, name="chat")
    with nobody_mode.turn_scope(policy):
        asyncio.run(chat_helpers.run_post_response_tasks(
            sess, None, "s1", "hello", "hi", None, {}, object(), object(), hook,
            agent_rounds=3, agent_tool_calls=3, skills_manager=object(), owner="alice"))
    return spawned, hook.fired


def test_after_a_turn_only_an_open_chat_learns_and_fires_its_webhook(monkeypatch):
    spawned, fired = _post_turn(monkeypatch, OPEN)
    assert spawned and fired == ["chat.completed"], "control: an open chat learns and fires"
    for policy in (KEPT_APART, KEEPS_NOTHING):
        spawned, fired = _post_turn(monkeypatch, policy)
        assert not spawned, "memory or a skill was learned from a chat that shares nothing"
        assert not fired, "a webhook carried a chat that shares nothing"


@pytest.mark.parametrize(("policy", "cached"), [(OPEN, True), (KEPT_APART, False), (KEEPS_NOTHING, False)])
def test_speech_is_cached_only_where_the_policy_allows(tmp_path, policy, cached):
    from services.tts.tts_service import TTSService
    service = TTSService.__new__(TTSService)
    service.cache_dir = tmp_path
    service.max_cache_bytes = 0
    with nobody_mode.turn_scope(policy):
        service._put_cache("k", b"RIFF....WAVE")
    assert bool(list(tmp_path.iterdir())) is cached

