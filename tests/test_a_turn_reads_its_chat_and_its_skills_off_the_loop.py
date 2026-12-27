# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a turn reads before its first round is read in a thread.

Everyone's requests share one event loop. A turn reads its chat for an ask for
the VM, and the first one after a start reads and parses the whole skills
library; a long chat or a slow disk is that turn's own wait and nobody else's."""
from __future__ import annotations

import threading
import time

import pytest

from src import vm_request as vmr
from tests.test_a_request_for_the_vm_is_done_on_its_screen import turn  # noqa: F401  (a fixture)


@pytest.fixture
def loop_thread():
    """`asyncio.run` drives the turn on the thread the test runs on."""
    return threading.get_ident()


def test_the_chat_is_read_for_the_vm_in_a_thread_and_only_its_newest_messages(turn, monkeypatch, loop_thread):  # noqa: F811
    seen = []
    real = vmr.standing

    def standing(messages):
        seen.append((threading.get_ident(), len(messages)))
        return real(messages)

    monkeypatch.setattr(vmr, "standing", standing)
    frames, _sent = turn(*(["Write a line about the sea"] * 90), "use the VM to install nginx")
    assert [n for _where, n in seen] == [60]
    assert all(where != loop_thread for where, _n in seen), "read on the event loop"
    assert [f["state"] for f in frames if f.get("type") == "vm_work"] == ["watch"], "the newest is still heard"


def test_the_skills_library_is_parsed_in_a_thread(turn, monkeypatch, loop_thread):  # noqa: F811
    from services.memory import skills
    skills.invalidate_skill_cache()
    where = []
    real = skills.SkillsManager._read_skill

    def read(self, path):
        where.append(threading.get_ident())
        return real(self, path)

    monkeypatch.setattr(skills.SkillsManager, "_read_skill", read)
    turn("Install nginx and deploy the site with docker")
    assert where, "nothing was parsed, so this proves nothing"
    assert loop_thread not in where


@pytest.mark.parametrize("text", ["why not " * 750, "\n" * 6000,
                                  "Please look at the report and fix the table so that the numbers add up. " * 85])
def test_a_message_that_names_no_screen_costs_one_look(text):
    vmr.read("warm")
    began = time.thread_time()
    for _ in range(20):
        assert vmr.read(text) is vmr.Ask.NONE
    assert time.thread_time() - began < 0.4
