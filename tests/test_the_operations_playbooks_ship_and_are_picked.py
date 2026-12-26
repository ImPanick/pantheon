# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2906` — how to run a job, for any maker's gear: the procedures behind an outage, a
patch round, a restore test, a swap. The right one is in front of the model when the
person's words are about it, and none is when they are not.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

import src.constants as constants
from netagent import diag as D
from services.memory.skill_format import Skill
from services.memory.skill_lint import MAX_DESCRIPTION, unknown_toolsets
from services.memory.skills import SkillsManager, invalidate_skill_cache

ROOT = Path(__file__).resolve().parents[1] / "library" / "pantheon" / "skills"
BOOKS = {p.parent.name: Skill.from_markdown(p.read_text(encoding="utf-8")) for p in sorted(ROOT.glob("*/SKILL.md"))
         if re.search(r"^category: operations$", p.read_text(encoding="utf-8"), re.M)}


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(constants, "DATA_DIR", str(tmp_path), raising=False)
    invalidate_skill_cache()
    yield SkillsManager(str(tmp_path))
    invalidate_skill_cache()


@pytest.mark.parametrize("name", sorted(BOOKS))
def test_a_playbook_is_whole_short_and_asks_only_what_can_be_asked(name):
    sk = BOOKS[name]
    text = (ROOT / name / "SKILL.md").read_text(encoding="utf-8")
    assert sk.name == name and sk.status == "published" and sk.source == "pantheon" and not sk.fits
    assert sk.procedure and sk.pitfalls and sk.verification and sk.when_to_use and len(sk.description) <= MAX_DESCRIPTION
    assert not unknown_toolsets(sk.requires_toolsets) and set(sk.requires_toolsets) <= {"infra", "host"}
    assert len(text) <= 3400, len(text)
    known = set(D.VERBS) | {"infra", "host", "telemetry", "playbooks", "undo", "add", "parts", "sizes", "latest"}
    for word in re.findall(r"`([a-z_]+)`", text):
        assert word in known, word
    assert not re.search(r"\b\d{1,3}(\.\d{1,3}){3}\b", text.replace("127.0.0.1", ""))


@pytest.mark.parametrize("words,book", [
    ("the wiki is down, find out why", "find-why-something-is-down"), ("patch the servers this weekend", "patch-machines-in-waves"),
    ("test a restore of the mail server backup", "prove-a-backup-restores"), ("which certificates run out soon?", "look-after-certificates"),
    ("add a VLAN for the cameras and a firewall rule for them", "change-a-network-safely"), ("do we have the capacity for another database?", "see-what-will-run-out"),
    ("make an inventory of everything in the rack", "take-stock-of-an-infrastructure"), ("the array is degraded, which disk is it?", "replace-failing-hardware"),
    ("deploy a container for the wiki", "put-a-new-server-to-work"), ("the connection from the shop to the office drops", "trace-a-connection"),
    ("what is exposed to the internet?", "check-what-is-exposed"), ("I need more subnets", "plan-network-addresses"),
])
def test_the_playbook_for_the_job_comes_with_the_words(store, words, book):
    offered = store.injectable_skills(owner="ada", active_toolsets={"infra", "host"})
    got = [s["name"] for s in store.get_relevant_skills(words, offered, threshold=0.25, max_items=3)]
    assert book in got, got


@pytest.mark.parametrize("words", ["write a poem about the sea", "what is on my calendar today?", "summarise this page for my manager", "thanks, that is all", "tone it down a little", "write a document about our values",
                                   "which film should I see tonight?"])
def test_no_playbook_comes_with_other_words(store, words):
    offered = store.injectable_skills(owner="ada", active_toolsets={"infra", "host"})
    assert not [s["name"] for s in store.get_relevant_skills(words, offered, threshold=0.25, max_items=5) if s["name"] in BOOKS]


def test_without_the_tools_there_are_no_playbooks(store):
    assert not [s for s in store.injectable_skills(owner="ada", active_toolsets={"web_search"}) if s["name"] in BOOKS]
