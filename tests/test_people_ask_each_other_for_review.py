# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2566` — people ask each other to review changes in a shared Code project.

Team collaboration plan, phase 8, part 3 (the plan: "review requests between
people"). Driven against the real routes and a real workstation daemon:

  * an owner or editor asks someone who can open the project to review
    files; the reviewer hears of it in their inbox, linked to the project;
  * a viewer can't ask, a person the project isn't shared with can't be
    asked, and nobody asks themselves;
  * only the reviewer answers, once: approve, or ask for changes with words;
    the asker hears of the answer; only the asker withdraws an open one;
  * each person sees the requests they made or were asked, and nothing
    once the project is no longer shared with them;
  * an erased account's shared projects stop being shared, the requests stay
    with a "Former member", and both reach a person's own export;
  * the Code window's palette offers both, and the inbox settings name the
    new kind.
"""
from __future__ import annotations

import pathlib

from tests.helpers.shared_code_project import as_, give, shared
from tests.helpers.shared_code_project import world  # noqa: F401

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _ask(w, who, project, **body):
    return w.client.post("/api/code/reviews", headers=as_(who), json={"project": project, **body})


def _listed(w, who, project):
    got = w.client.get("/api/code/reviews", headers=as_(who), params={"project": project})
    assert got.status_code == 200, got.text
    return got.json()["reviews"]


def _notes_for(w, who):
    from core.database import Notification
    from src.owner_ids import account_id_of
    db = w.db()
    try:
        return [(n.kind, n.title, n.link) for n in db.query(Notification)
                .filter(Notification.recipient_id == account_id_of(who)).all()]
    finally:
        db.close()


def _team(w):
    got = shared(w, files={"app.py": "print('hi')\n", "lib.py": "x = 1\n"})
    give(w, got["id"], name="bob", role="editor")
    give(w, got["id"], name="carol", role="viewer")
    return got


# ── asking ──────────────────────────────────────────────────────────────────

def test_an_editor_asks_the_owner_and_the_owner_hears_of_it(world):
    w = world
    got = _team(w)
    asked = _ask(w, "bob", got["path"], reviewer="ada", files=["app.py", "/lib.py"], note="the loop")
    assert asked.status_code == 200, asked.text
    r = asked.json()
    assert r["files"] == ["app.py", "lib.py"] and r["state"] == "open"
    assert r["by"] == "bob" and r["reviewer"] == "ada" and r["mine"] and not r["for_me"]
    notes = [n for n in _notes_for(w, "ada") if n[0] == "review"]
    assert len(notes) == 1
    kind, title, link = notes[0]
    assert title == f"bob asked you to review 2 files in {got['name']}"
    assert link.startswith("#/code/") and got["path"].split("/")[-1] in link
    # The reviewer sees it as theirs to answer.
    mine = _listed(w, "ada", got["path"])
    assert [x["id"] for x in mine] == [r["id"]] and mine[0]["for_me"]


def test_a_viewer_cannot_ask_and_a_stranger_cannot_be_asked(world):
    w = world
    got = _team(w)
    viewer = _ask(w, "carol", got["path"], reviewer="ada", files=["app.py"])
    assert viewer.status_code == 403
    assert "Only the people who edit this project" in viewer.json()["detail"]
    stranger = _ask(w, "ada", got["path"], reviewer="dave", files=["app.py"])
    assert stranger.status_code == 409 and "Share it with them first" in stranger.json()["detail"]
    self_ = _ask(w, "ada", got["path"], reviewer="ada", files=["app.py"])
    assert self_.status_code == 400
    outside = _ask(w, "dave", got["path"], reviewer="ada", files=["app.py"])
    assert outside.status_code == 404
    escape = _ask(w, "ada", got["path"], reviewer="bob", files=["../../etc/passwd"])
    assert escape.status_code == 400
    assert _notes_for(w, "dave") == [] and not any(n[0] == "review" for n in _notes_for(w, "ada"))


def test_a_project_nobody_shares_takes_no_review(world):
    from tests.helpers.shared_code_project import own_project
    w = world
    root = own_project(w, "ada", {"a.py": "1\n"})
    got = _ask(w, "ada", root, reviewer="bob", files=["a.py"])
    assert got.status_code == 409 and "share the project first" in got.json()["detail"]


# ── answering ───────────────────────────────────────────────────────────────

def test_only_the_reviewer_answers_and_only_once(world):
    w = world
    got = _team(w)
    rid = _ask(w, "ada", got["path"], reviewer="bob", files=["app.py"]).json()["id"]
    url = f"/api/code/reviews/{rid}/answer"
    assert w.client.post(url, headers=as_("carol"), json={"verdict": "approve"}).status_code == 404
    assert w.client.post(url, headers=as_("ada"), json={"verdict": "approve"}).status_code == 404
    assert w.client.post(url, headers=as_("bob"), json={"verdict": "maybe"}).status_code == 400
    no_words = w.client.post(url, headers=as_("bob"), json={"verdict": "changes"})
    assert no_words.status_code == 400 and no_words.json()["detail"] == "Say what to change."
    done = w.client.post(url, headers=as_("bob"), json={"verdict": "changes", "text": "rename x"})
    assert done.status_code == 200 and done.json()["state"] == "changes"
    assert done.json()["answer"] == "rename x" and done.json()["answered_at"]
    again = w.client.post(url, headers=as_("bob"), json={"verdict": "approve"})
    assert again.status_code == 409
    titles = [n[1] for n in _notes_for(w, "ada") if n[0] == "review"]
    assert titles == [f"bob asked for changes to your change in {got['name']}"]


def test_the_asker_withdraws_an_open_request(world):
    w = world
    got = _team(w)
    rid = _ask(w, "ada", got["path"], reviewer="bob", files=["app.py"]).json()["id"]
    url = f"/api/code/reviews/{rid}/withdraw"
    assert w.client.post(url, headers=as_("bob")).status_code == 404
    out = w.client.post(url, headers=as_("ada"))
    assert out.status_code == 200 and out.json()["state"] == "withdrawn"
    late = w.client.post(f"/api/code/reviews/{rid}/answer", headers=as_("bob"), json={"verdict": "approve"})
    assert late.status_code == 409


def test_each_person_sees_their_own_requests_and_none_once_unshared(world):
    w = world
    got = _team(w)
    give(w, got["id"], name="dave", role="editor")
    a = _ask(w, "ada", got["path"], reviewer="bob", files=["app.py"]).json()["id"]
    b = _ask(w, "dave", got["path"], reviewer="ada", files=["lib.py"]).json()["id"]
    assert {x["id"] for x in _listed(w, "ada", got["path"])} == {a, b}
    assert [x["id"] for x in _listed(w, "bob", got["path"])] == [a]
    assert _listed(w, "carol", got["path"]) == []
    # Bob loses the share: he sees nothing, and can't answer.
    shares = w.client.get(f"/api/code/projects/{got['id']}/shares", headers=as_("ada")).json()["shares"]
    bobs = next(s for s in shares if s.get("name") == "bob")
    gone = w.client.delete(f"/api/code/projects/{got['id']}/shares/{bobs['id']}", headers=as_("ada"))
    assert gone.status_code == 200
    assert _listed(w, "bob", got["path"]) == []
    late = w.client.post(f"/api/code/reviews/{a}/answer", headers=as_("bob"), json={"verdict": "approve"})
    assert late.status_code == 404


# ── an account going away, and its export ──────────────────────────────────

def test_an_erased_owner_stops_sharing_and_the_reviews_say_former_member(world):
    from src import code_projects, code_reviews
    from src.owner_ids import account_id_of
    w = world
    got = _team(w)
    _ask(w, "bob", got["path"], reviewer="ada", files=["app.py"])
    bob, ada = account_id_of("bob"), account_id_of("ada")
    assert [p["path"] for p in code_projects.export_for(ada)] == [got["path"]]
    assert len(code_reviews.export_for(bob)) == 1
    assert code_projects.forget_account(ada) == 1
    assert code_projects.export_for(ada) == []
    # Nothing Bob wrote is deleted; the request stays in his export.
    kept = code_reviews.export_for(bob)
    assert len(kept) == 1 and kept[0]["mine"] and kept[0]["project"] is None
    from unittest import mock
    with mock.patch.object(code_reviews.grants, "name_of", return_value=None):
        assert code_reviews.export_for(bob)[0]["reviewer"] == "Former member"


def test_erase_and_export_reach_shared_projects_and_reviews():
    auth_routes = (ROOT / "routes" / "auth_routes.py").read_text(encoding="utf-8")
    start = auth_routes.index("def _erase_deleted(")
    end = auth_routes.find("\n    def ", start + 10)
    body = auth_routes[start:end if end > 0 else None]
    assert "from src.code_projects import forget_account as forget_projects" in body
    assert "forget_projects(account_id)" in body
    account_data = (ROOT / "src" / "account_data.py").read_text(encoding="utf-8")
    assert "_export_code_projects(zf, name, auth_manager, manifest)" in account_data
    assert '"database/code_reviews.json"' in account_data


# ── the window and the inbox ────────────────────────────────────────────────

def test_the_palette_offers_review_and_the_inbox_names_it():
    js = (ROOT / "static" / "js" / "codeWindow.js").read_text(encoding="utf-8")
    assert "['Ask someone to review…', '', () => _askReview()]" in js
    assert "['Review requests…', '', () => _reviewRequests()]" in js
    assert "/api/code/reviews/${encodeURIComponent(r.id)}/answer" in js
    from src import notifications
    assert "review" in notifications.KINDS and notifications.KIND_WORDS["review"]
