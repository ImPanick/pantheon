# SPDX-License-Identifier: AGPL-3.0-or-later
"""An issue's card closes its issue once QA passes (`B2465`, Boards phase five).

The owner's ruling, 2026-12-10: "when the test passes (actual QA) and the issue
is confirmed done, then the issue is closed. When closing a GH issue, we
annotate the fix."
Pinned here (`src/boards/issues.py` closing, `src/boards/qa.py` result):
  * the issue closes only when a person moved the card to Done and its QA
    passed: the tester's "QA: pass", or a builder Pantheon found can see;
  * Pantheon comments on the issue first, with what changed, where, and the
    QA, then closes it as completed; once per move to Done;
  * until QA passes the issue stays open, and the card says why, once;
  * a token without write access is a sentence on the card, and the comment
    isn't sent twice.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from src.boards import goals as G
from src.boards import issues as I
from src.boards import qa as Q
from src.boards import service as S
from tests.helpers.apollo_db import apollo_db  # noqa: F401  (fixture)
from tests.helpers.signed_in import ADMIN

ADA = S.Actor(ADMIN)
BUILDER = ("http://lmstudio:1234/v1/chat/completions", "qwen/qwen3-coder-30b")
SEER = ("http://lmstudio:1234/v1/chat/completions", "google/gemma-3-27b")
BUILT = ("Fixed the crash.\n\n## QA hand-off\nWhat changed: saving no longer crashes when the "
         "title is empty.\nHow to run it: docker compose up, open localhost:8000/notes.\n"
         "What to check: saving a note with no title works.")
PASSED = "- Saving with no title: pass, the note saved.\n\nQA: pass"
ISSUE = "https://github.com/ada/pantheon/issues/7"


def _no_writer(owner, text):
    return None


@pytest.fixture
def world(apollo_db, monkeypatch):  # noqa: F811
    """A linked board, a text-only builder, a tester that can see, and a
    forge that records every write."""
    import routes.board_routes as board_routes
    monkeypatch.setattr(board_routes, "SessionLocal", apollo_db)
    monkeypatch.setattr("src.boards.pulse.nudge", lambda: None)
    for d in (I._tried, I._cursor, I._failed, I._close_tried):
        d.clear()
    st = {"db": apollo_db, "sees": {BUILDER[1]: False, SEER[1]: True}, "builder": BUILDER,
          "reports": {}, "sent": [], "answer": {}, "token": ("ada", "tok-ada")}
    monkeypatch.setattr("src.apollo.runs.goal_model",
                        lambda db, owner, task: (st["builder"][0], st["builder"][1], True))
    monkeypatch.setattr("src.chat_helpers.vision_answer", lambda model, url="": st["sees"].get(model))
    monkeypatch.setattr(Q, "_final_report", lambda db, goal: st["reports"].get(goal.id, ""))
    monkeypatch.setattr("src.document_processor._resolve_vl_model",
                        lambda configured, owner=None: (SEER[0], SEER[1], {}))
    monkeypatch.setattr("src.settings.load_settings", lambda: {"vision_enabled": True, "vision_model": ""})
    monkeypatch.setattr("src.endpoint_resolver.resolve_vision_fallback_candidates", lambda owner=None: [])
    monkeypatch.setattr("src.endpoint_resolver.usable_model_problem", lambda *a, **kw: "")
    monkeypatch.setattr("src.apollo.runs.pick_model", lambda *a, **kw: None)
    monkeypatch.setattr("src.model_swap.plan", lambda url, model, **kw: {"say": ""})
    monkeypatch.setattr("src.git_accounts.credential_for", lambda db, owner, host: st["token"])
    monkeypatch.setattr("src.git_accounts.hosts", lambda db, owner: [])

    async def send(method, url, headers, body):
        st["sent"].append({"method": method, "url": url, "body": body,
                           "auth": headers.get("Authorization") or headers.get("PRIVATE-TOKEN")})
        return SimpleNamespace(status_code=st["answer"].get(method, 201 if method == "POST" else 200))
    monkeypatch.setattr(I, "_send", send)
    return st


def _linked(db, repo=("github", "github.com", "ada/pantheon"), url=ISSUE, autopilot="suggest"):
    b = S.create_board(db, ADA, name="Pantheon", key="PAN", autopilot=autopilot)
    db.commit()
    forge, host, path = repo
    S.record(db, b, None, "issues_linked", ADA, forge=forge, host=host, path=path, by=ADMIN)
    I.apply(db, b, {"forge": forge, "host": host, "path": path},
            [{"number": 7, "title": "Crash on save", "body": "It crashes.", "labels": ["bug"],
              "open": True, "url": url, "author": "sam"}])
    db.commit()
    return b


def _built(st, db, b):
    """The issue's card worked by its goal to done, so it sits in Review."""
    from src.apollo import tasks as T
    got = G.delegate(db, ADA, "PAN-1", start=False, pick=_no_writer)
    db.commit()
    st["reports"][got["goal"].id] = BUILT
    T.set_state(got["goal"], "done", outcome="Crash fixed")
    db.commit()
    return got["card"]


def _pulse(db, b):
    from src.boards import pulse
    db.refresh(b)
    out = pulse.pass_board(db, b)
    db.commit()
    return out


def _tested(st, db, b, report=PASSED):
    """The QA card handed on, run, and finished with `report`."""
    from src.apollo import tasks as T
    out = _pulse(db, b)
    assert out["handed"], "a builder that can't see hands QA on"
    qa = G.delegate(db, ADA, "PAN-2", start=False, pick=_no_writer)
    db.commit()
    st["reports"][qa["goal"].id] = report
    T.set_state(qa["goal"], "done", outcome="Tested")
    db.commit()


def _done(db, card):
    S.move_card(db, ADA, card.id, "done")
    db.commit()


def _close(**kw):
    return asyncio.run(I.close_done(**kw))


def _comments(db, card):
    db.expire_all()
    return [c["body"] for c in S.card_view(db, ADA, card.id)["comments"]]


def test_a_verdict_is_read_from_the_last_qa_line():
    assert Q.verdict_of("checks...\nQA: pass") == "pass"
    assert Q.verdict_of("**QA:** Passed") == "pass"
    assert Q.verdict_of("QA — fail") == "fail"
    assert Q.verdict_of("QA: pass\nthen I found more\nQA verdict: FAIL") == "fail", "the last one"
    assert Q.verdict_of("## QA hand-off\nWhat changed: ...") is None
    assert Q.verdict_of("Everything passed.") is None, "no verdict line, no verdict"
    assert "QA: pass" in Q.QA_LEAD["steps"][-1] and "QA: fail" in Q.QA_LEAD["steps"][-1]
    assert "QA: pass" in G.HANDOFF_ASK, "a builder that can see may say so itself"


def test_qa_passed_and_done_closes_the_issue_with_a_note_on_the_fix(world):
    db = world["db"]()
    b = _linked(db)
    card = _built(world, db, b)
    _tested(world, db, b)
    assert _close() == 0, "QA passed, but Done is the person's call"
    assert world["sent"] == []
    card.pr_url = "https://github.com/ada/pantheon/pull/9"
    db.commit()
    _done(db, card)
    assert _close() == 1
    post, close = world["sent"]
    assert post["method"] == "POST" and post["url"] == "https://api.github.com/repos/ada/pantheon/issues/7/comments"
    note = post["body"]["body"]
    assert note.startswith("Fixed, and QA passed.")
    assert "saving no longer crashes when the title is empty" in note, "what changed, from the hand-off"
    assert "How to run it" not in note and "docker compose" not in note
    assert "https://github.com/ada/pantheon/pull/9" in note, "where"
    assert "gemma-3-27b" in note and "PAN-2" in note and "Saving with no title: pass" in note
    assert "QA: pass" not in note, "the verdict line is said in words, once"
    assert "card PAN-1" in note
    assert close == {"method": "PATCH", "url": "https://api.github.com/repos/ada/pantheon/issues/7",
                     "body": {"state": "closed", "state_reason": "completed"}, "auth": "Bearer tok-ada"}
    db.expire_all()
    assert any("closed issue #7 on GitHub" in c for c in _comments(db, card))
    assert I._issue_state(db, card)[0] == "closed"
    assert _close() == 0 and len(world["sent"]) == 2, "once"


def test_a_reopened_issue_stays_open_until_the_card_is_done_again(world):
    db = world["db"]()
    b = _linked(db)
    card = _built(world, db, b)
    _tested(world, db, b)
    _done(db, card)
    _close()
    I.apply(db, b, {"forge": "github", "host": "github.com", "path": "ada/pantheon"},
            [{"number": 7, "title": "Crash on save", "body": "It crashes.", "labels": ["bug"],
              "open": True, "url": ISSUE, "author": "sam"}])
    db.commit()
    assert I._issue_state(db, card)[0] == "open"
    assert _close() == 0 and len(world["sent"]) == 2, "a person reopened it upstream; it stays open"
    S.move_card(db, ADA, card.id, "review")
    db.commit()
    _done(db, card)
    assert _close() == 1 and len(world["sent"]) == 4, "moved to Done again, it closes again"


def test_qa_failing_or_not_run_keeps_the_issue_open_and_says_why_once(world):
    db = world["db"]()
    b = _linked(db)
    card = _built(world, db, b)
    _tested(world, db, b, report="- Saving with no title: fail, it still crashed.\n\nQA: fail")
    _done(db, card)
    assert _close() == 0 and _close() == 0
    assert world["sent"] == [], "nothing is written while QA fails"
    said = [c for c in _comments(db, card) if "stays open" in c]
    assert said == ["The issue stays open on GitHub: QA (PAN-2) failed. It closes on its own once QA passes."]


def test_a_card_moved_to_done_before_qa_still_gets_qa_and_then_closes(world):
    db = world["db"]()
    b = _linked(db)
    card = _built(world, db, b)
    _done(db, card)
    assert _close() == 0
    assert any("QA hasn't run on this card" in c for c in _comments(db, card))
    _tested(world, db, b)
    assert _close() == 1, "QA ran on the Done card, passed, and the issue closed"


def test_a_builder_that_can_see_may_pass_its_own_check(world):
    db = world["db"]()
    world["builder"] = SEER
    b = _linked(db)
    card = _built(world, db, b)
    assert _pulse(db, b)["handed"] == [], "it can see, so no tester"
    _done(db, card)
    assert _close() == 0, "no verdict line yet"
    assert any("didn't say whether its own check passed" in c for c in _comments(db, card))
    world["reports"][card.goal_id] = BUILT + "\n\nQA: pass"
    assert _close() == 1
    assert "gemma-3-27b ran it and checked it by eye. Every check passed." in world["sent"][0]["body"]["body"]


def test_a_token_without_write_access_is_a_sentence_and_the_note_isnt_sent_twice(world):
    db = world["db"]()
    b = _linked(db)
    card = _built(world, db, b)
    _tested(world, db, b)
    _done(db, card)
    world["answer"]["PATCH"] = 403
    assert _close() == 0
    said = [c for c in _comments(db, card) if c.startswith("QA passed, but")]
    assert len(said) == 1 and "needs write access to issues" in said[0]
    assert _close() == 0 and len(world["sent"]) == 2, "it waits before trying again"
    world["answer"].clear()
    from datetime import timedelta
    from src.utc_clock import utcnow_naive
    assert _close(now=utcnow_naive() + I.SYNC_EVERY + timedelta(seconds=1)) == 1
    assert [s["method"] for s in world["sent"]] == ["POST", "PATCH", "PATCH"], "the note went once"


def test_no_token_means_no_write(world):
    db = world["db"]()
    world["token"] = None
    b = _linked(db)
    card = _built(world, db, b)
    _tested(world, db, b)
    _done(db, card)
    assert _close() == 0 and world["sent"] == []
    assert any("needs a token for github.com" in c for c in _comments(db, card))


def test_gitlab_gets_a_note_and_a_close_event(world):
    db = world["db"]()
    b = _linked(db, repo=("gitlab", "gitlab.com", "team/app"), url="https://gitlab.com/team/app/-/issues/7")
    card = _built(world, db, b)
    _tested(world, db, b)
    _done(db, card)
    assert _close() == 1
    post, close = world["sent"]
    assert post["url"] == "https://gitlab.com/api/v4/projects/team%2Fapp/issues/7/notes"
    assert close["method"] == "PUT" and close["body"] == {"state_event": "close"}
    assert close["auth"] == "tok-ada"
