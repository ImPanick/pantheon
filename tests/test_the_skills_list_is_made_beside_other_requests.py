# SPDX-License-Identifier: AGPL-3.0-or-later
"""The skills list is made beside other requests, not in front of them.

Every page asks for `GET /api/skills` twice as it opens. The answer compares
each skill with every other and is half a megabyte of JSON, and all of it ran
on the event loop: found by `scripts/load_suite.py`, where it was the largest
single share of the server's time as people came in, and everybody else's
request and streamed reply waited for it.

Now the answer is made on a worker thread, and two skills are compared once for
everyone: the shipped ones are the same for each person who opens a page.
"""
import threading

from fastapi import FastAPI
from fastapi.testclient import TestClient

from routes import skills_routes
from routes.skills_routes import setup_skills_routes
from services.memory import skill_lint
from services.memory.skills import SkillsManager


def _app(tmp_path):
    app = FastAPI()
    app.include_router(setup_skills_routes(SkillsManager(str(tmp_path))))

    @app.get("/loop")
    async def loop():
        return threading.get_ident()
    return app


def test_the_list_leaves_the_event_loop_free(tmp_path, monkeypatch):
    seen, compare = [], skills_routes.overlap_map

    def watched(skills):
        seen.append(threading.get_ident())
        return compare(skills)
    monkeypatch.setattr(skills_routes, "overlap_map", watched)
    with TestClient(_app(tmp_path)) as client:
        event_loop = client.get("/loop").json()
        assert client.get("/api/skills").json()["count"] > 20, "the shipped skills are not in this list"
    assert seen and event_loop not in seen


def test_two_skills_are_compared_once_however_often_the_list_is_asked_for(tmp_path):
    with TestClient(_app(tmp_path)) as client:
        first = client.get("/api/skills").json()
        compared = skill_lint._token_jaccard.cache_info().misses
        assert client.get("/api/skills").json() == first
        assert skill_lint._token_jaccard.cache_info().misses == compared


def test_a_skill_that_changed_is_compared_again():
    def skill(name, *steps):
        return {"name": name, "description": "", "procedure": list(steps)}
    same, other = "stop the web server and empty its logs", "bake bread with rye flour overnight"
    before = skill_lint.overlap_map([skill("one", same), skill("two", same)])
    after = skill_lint.overlap_map([skill("one", same), skill("two", other)])
    assert before["one"] and before["two"]
    assert after == {"one": [], "two": []}


def test_the_numbers_are_the_shared_words_over_all_the_words():
    a = {"name": "", "procedure": ["alpha bravo charlie delta"]}
    b = {"name": "", "procedure": ["charlie delta echo"]}
    assert skill_lint.skill_similarity(a, b) == 2 / 5
    assert skill_lint.skill_similarity(a, {}) == skill_lint.skill_similarity({}, {}) == 0.0
