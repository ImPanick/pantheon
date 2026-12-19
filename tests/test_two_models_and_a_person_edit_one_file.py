# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2591`. Two models and a person change one file at once, and nobody's
work is lost.

The owner, 2026-12-19: *"those two can write into the IDE in parallel, so..
LLM + LLM + Human coding all at once... Everything writes its logs/changes/notes
into the respective files etc."*

Before this row a second chat's every write to a file another running chat
had written was refused (`B2438`), because a whole `write_file` from a chat
that read the file earlier replaced whatever had changed since. Now each chat's
whole read of a file is kept, and its whole write is merged onto what is there
(`code_claims.merge_onto`, `code_live.merge3`), so the other chat's and the
person's changes stay. Driven through `run_in_workstation` against a real
workstation daemon, as `test_the_code_chats_run_side_by_side.py` is.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, Dict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers.workstation_daemon import running_workstation

_USERS = {"ann": {"admin": False, "privs": {"can_use_workstation": True}}}


class _Auth:
    is_configured = True

    def is_admin(self, username):
        return False

    def get_privileges(self, username):
        return dict(_USERS.get(username, {}).get("privs", {}))


@pytest.fixture
def running(monkeypatch):
    from src import agent_runs, code_claims
    live = set()
    monkeypatch.setattr(agent_runs, "is_active", lambda sid: sid in live)
    code_claims._reset()
    yield live
    code_claims._reset()


# ── the merge, on its own ────────────────────────────────────────────────────

def test_a_whole_write_made_from_an_old_read_keeps_what_changed_since():
    from src.code_claims import merge_onto
    base = "def a():\n    return 1\n\n\ndef b():\n    return 2\n"
    theirs = base.replace("return 2", "return 20")          # the other chat, meanwhile
    mine = base.replace("return 1", "return 10")            # this chat, from its read
    assert merge_onto(base, theirs, mine) == base.replace("return 1", "return 10").replace(
        "return 2", "return 20")
    # Nothing changed since the read: the write is the write.
    assert merge_onto(base, base, mine) == mine


def test_what_a_chat_read_is_kept_per_chat_and_dropped_when_too_big(running):
    from src import code_claims as C
    C.note_read(("ws", "ann", "a"), "/p/x.py", "x = 1\n")
    assert C.read_base(("ws", "ann", "a"), "/p/x.py") == "x = 1\n"
    assert C.read_base(("ws", "ann", "b"), "/p/x.py") is None, "another chat never read it"
    C.note_read(("ws", "ann", "a"), "/p/x.py", "x" * (C.READ_MAX_BYTES + 1))
    assert C.read_base(("ws", "ann", "a"), "/p/x.py") is None
    C.note_read(("ws", "ann", "a"), "/p/y.py", "y\n")
    C.forget_read(("ws", "ann", "a"), "/p/y.py")
    assert C.read_base(("ws", "ann", "a"), "/p/y.py") is None


def test_a_merging_write_goes_ahead_and_says_who_else_is_on_the_file(running):
    from src import code_claims as C
    running.update({"a", "b"})
    assert C.take("ann", ["/p/x.py"], "a") is None
    assert C.take("ann", ["/p/x.py"], "b") == {"path": "/p/x.py", "session": "a"}
    assert C.take("ann", ["/p/x.py"], "b", merging=True) == {
        "path": "/p/x.py", "session": "a", "shared": True}
    # The hold stays with the chat that took it.
    assert [h["session"] for h in C.held("ann")] == ["a"]


# ── driven: two chats and a person, on a real workstation ───────────────────

@pytest.fixture
def code(tmp_path, monkeypatch, running):
    import core.auth
    import routes.code_routes as code_routes
    import src.settings as S
    from workstation import protocol as P

    monkeypatch.setattr(core.auth, "AuthManager", _Auth)
    monkeypatch.delenv(P.URL_ENV, raising=False)
    monkeypatch.delenv(P.TOKEN_ENV, raising=False)
    values: Dict[str, Any] = {}
    real = S.get_setting
    monkeypatch.setattr(S, "get_setting",
                        lambda key, default=None: values[key] if key in values else real(key, default))
    code_routes._vetted.clear()
    with running_workstation(tmp_path) as ws:
        values.update({"workstation_enabled": True, "workstation_url": ws.url,
                       "workstation_token": ws.token, "workstation_sudo": False})
        app = FastAPI()
        app.state.auth_manager = _Auth()
        app.include_router(code_routes.setup_code_routes())
        yield type("Code", (), {"client": TestClient(app), "running": running})
    code_routes._vetted.clear()


def _project(files: Dict[str, str]) -> str:
    from src.agent_tools.workstation_tools import _home_path
    from src.workstation_access import workstation_for
    client, account = workstation_for("ann", auth_manager=_Auth())

    async def make():
        home = await _home_path(client, account)
        root = f"{home}/projects/together"
        await client.write(account, f"{root}/.keep", b"", make_dirs=True)
        for rel, text in files.items():
            await client.write(account, f"{root}/{rel}", text.encode(), make_dirs=True)
        return root
    return asyncio.run(make())


def _run(tool, content, root, session):
    from src.agent_tools.workstation_tools import run_in_workstation
    return asyncio.run(run_in_workstation(tool, content, owner="ann", session_id=session,
                                          workspace=root))[1]


def _cat(root, rel):
    from src.workstation_access import workstation_for
    client, account = workstation_for("ann", auth_manager=_Auth())

    async def go():
        return (await client.exec(account, f"cat -- {rel}", cwd=root))["stdout"]
    return asyncio.run(go())


def _type(root, rel, text):
    """The person saving in the editor: a write that is no chat's."""
    from src.workstation_access import workstation_for
    client, account = workstation_for("ann", auth_manager=_Auth())

    async def go():
        await client.write(account, f"{root}/{rel}", text.encode())
    asyncio.run(go())


APP = "def greet():\n    return 'hi'\n\n\ndef add(a, b):\n    return a + b\n\n\ndef main():\n    pass\n"


def test_two_chats_and_the_person_change_one_file_and_all_three_changes_stay(code):
    root = _project({"app.py": APP})
    code.running.update({"lane-1", "lane-2"})
    # Both chats read the file whole.
    assert _run("read_file", "app.py", root, "lane-1")["exit_code"] == 0
    assert _run("read_file", "app.py", root, "lane-2")["exit_code"] == 0
    # lane-1 writes the file whole with its change: it holds the file now.
    one = APP.replace("return 'hi'", "return 'hello'")
    assert not _run("write_file", f"app.py\n{one}", root, "lane-1").get("error")
    # The person types meanwhile.
    _type(root, "app.py", one.replace("    pass\n", "    print(greet())\n"))
    # lane-2 writes the file whole from its old read: merged, not replaced.
    two = APP.replace("return a + b", "return int(a) + int(b)")
    got = _run("write_file", f"app.py\n{two}", root, "lane-2")
    assert not got.get("error"), got
    note = got.get("note", "")
    assert "changed after you read it" in note and "merged" in note
    assert "also being changed by another of your chats" in note
    now = _cat(root, "app.py")
    assert "return 'hello'" in now, "lane-1's change stays"
    assert "print(greet())" in now, "the person's typing stays"
    assert "return int(a) + int(b)" in now, "lane-2's change lands"
    # lane-2 knows the file as it wrote it now: its next whole write is plain.
    three = now.replace("def main", "def run")
    assert not _run("write_file", f"app.py\n{three}", root, "lane-2").get("error")
    assert _cat(root, "app.py") == three


def test_a_chat_that_never_read_the_file_is_still_turned_away(code):
    root = _project({"app.py": APP})
    code.running.update({"lane-1", "lane-2"})
    assert not _run("write_file", f"app.py\n{APP}# lane-1\n", root, "lane-1").get("error")
    refused = _run("write_file", "app.py\nprint('blind')\n", root, "lane-2")
    assert refused.get("exit_code") == 1 and "haven't read it whole" in refused["error"]
    assert _cat(root, "app.py") == f"{APP}# lane-1\n"
    # Reading it first is the way in.
    assert _run("read_file", "app.py", root, "lane-2")["exit_code"] == 0
    got = _run("write_file", f"app.py\n{APP}# lane-1\n# lane-2\n", root, "lane-2")
    assert not got.get("error"), got
    assert _cat(root, "app.py") == f"{APP}# lane-1\n# lane-2\n"


def test_a_part_read_is_not_a_read_of_the_whole_file(code):
    root = _project({"app.py": APP})
    code.running.update({"lane-1", "lane-2"})
    assert not _run("write_file", f"app.py\n{APP}# lane-1\n", root, "lane-1").get("error")
    assert _run("read_file", json.dumps({"path": "app.py", "offset": 1, "limit": 2}),
                root, "lane-2")["exit_code"] == 0
    refused = _run("write_file", "app.py\nprint('part')\n", root, "lane-2")
    assert refused.get("exit_code") == 1


# ── a friend works beside the chat (`subtask` with a model) ─────────────────

from types import SimpleNamespace  # noqa: E402

from tests.helpers.apollo_db import apollo_db  # noqa: E402,F401  (fixture)

ADA, CHAT = "ada", "chat-ada-1"
PROJECT = "/home/ada/projects/shop"
LOCAL = "http://localhost:8080/v1/chat/completions"


@pytest.fixture
def fleet_db(apollo_db, monkeypatch):
    known = {CHAT: SimpleNamespace(id=CHAT, owner=ADA, name="Fix the cart",
                                   endpoint_url=LOCAL, model="qwen-local")}
    mgr = SimpleNamespace(get_session=lambda sid: known.get(sid))
    monkeypatch.setattr("src.ai_interaction.get_session_manager", lambda: mgr)
    monkeypatch.setattr("src.apollo.lead.pick_lead", lambda owner, text, **k: None)
    d = apollo_db()
    yield d
    d.close()


def _friend(model, url, billed):
    from src.phone_a_friend import Friend
    return Friend(url=url, model=model, headers={}, endpoint_label="Box", billed=billed, why="")


def test_a_sub_task_on_a_friend_runs_on_the_friends_model(fleet_db, monkeypatch):
    from core.database import ScheduledTask
    from src import code_children as CC
    from src import phone_a_friend as paf
    asked = []

    def pick(spec, **k):
        asked.append((spec, k.get("student_model")))
        return _friend("gemma-27b", "http://127.0.0.1:1234/v1", False)

    monkeypatch.setattr(paf, "pick_friend", pick)
    child, run, why = CC.hand_off(fleet_db, ADA, CHAT, agent="general", description="fix tax",
                                  prompt="Fix the tax rounding, report the diff.",
                                  workspace=PROJECT, model="friend")
    fleet_db.commit()
    assert asked == [("auto", "qwen-local")], "friend is the one the chat would phone"
    assert child.title == "General on gemma-27b: fix tax"
    st = fleet_db.query(ScheduledTask).filter(ScheduledTask.id == run).first()
    assert (st.endpoint_url, st.model) == ("http://127.0.0.1:1234/v1", "gemma-27b")


def test_a_model_nobody_has_is_refused_in_a_sentence(fleet_db, monkeypatch):
    from src import code_children as CC
    from src import phone_a_friend as paf
    monkeypatch.setattr(paf, "pick_friend", lambda spec, **k: None)
    with pytest.raises(CC.ChildRefused, match="no model 'nope'"):
        CC.hand_off(fleet_db, ADA, CHAT, agent="general", description="x", prompt="y",
                    workspace=PROJECT, model="nope")


def test_a_sub_task_on_a_paid_model_is_asked_about_every_time(monkeypatch):
    from src import phone_a_friend as paf
    from src.tool_capabilities import self_escalation_for
    paf.forget_picks()
    monkeypatch.setattr(paf, "_pick",
                        lambda spec, **k: _friend("frontier-large", "https://api.x.test/v1", True))
    call = json.dumps({"action": "start", "agent": "general", "description": "x", "prompt": "y",
                       "model": "frontier-large"})
    paf.warm("subtask", call)
    esc = self_escalation_for("subtask", call)
    assert esc is not None and "start a sub-task on frontier-large on Box, a paid API" in esc.words
    assert self_escalation_for("subtask", json.dumps({"action": "start", "agent": "general",
                                                      "description": "x", "prompt": "y"})) is None
    paf.forget_picks()
    monkeypatch.setattr(paf, "_pick",
                        lambda spec, **k: _friend("gemma-27b", "http://127.0.0.1:1234/v1", False))
    paf.warm("subtask", call)
    assert self_escalation_for("subtask", call) is None
    # A pick the gate hasn't seen made fails high: it asks.
    paf.forget_picks()
    assert self_escalation_for("subtask", call) is not None
