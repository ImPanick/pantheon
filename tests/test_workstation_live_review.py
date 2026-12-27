# SPDX-License-Identifier: AGPL-3.0-or-later
"""A shared source line is never silently changed by an older agent draft."""
import asyncio
import json
from pathlib import Path

import pytest

from src import code_live as live
from tests.helpers.shared_code_project import as_, give, shared, world  # noqa: F401
from tests.test_people_and_agents_edit_one_file_live import _Disk, _live, _project, code  # noqa: F401

BASE = "const time = clock(pass, 'UTC');\nconst id = 'OSL';\n"
TEAM = BASE.replace("'UTC'", "'UTC', '12h'")
AGENT = BASE.replace("'UTC'", "site.timeZone")
COMBINED = TEAM.replace("'UTC'", "site.timeZone")
PATH = "/p/card.ts"


@pytest.fixture(autouse=True)
def fresh():
    live._reset_for_tests()
    yield
    live._reset_for_tests()


def change(old, new, client="left"):
    return [{"clientID": client, "changes": live.to_json(old, live.diff(old, new))}]


async def joined():
    disk = _Disk({PATH: BASE})
    await live.join(disk, "acct", PATH, user="ann", name="Ann", client_id="left", autosave=False)
    await live.join(disk, "acct", PATH, user="bob", name="Bob", client_id="right", autosave=False)
    return disk, live.doc_for("acct", PATH)


async def push(doc, after):
    response = await live.push("acct", PATH, user="ann", client_id="left", version=doc.version,
                               updates=change(doc.text, after))
    assert response["ok"]


async def decide(action, doc, version=None):
    return await live.review("acct", PATH, user="bob", client_id="right", action=action,
                             proposal=next(iter(doc.proposals)),
                             version=doc.version if version is None else version)


@pytest.mark.asyncio
async def test_overlap_is_visible_to_both_and_requires_a_second_fresh_decision():
    disk, doc = await joined()
    async with live.AgentTurn("acct", "main", "Apollo") as turn:
        await turn.preview(PATH, AGENT)
        got = await live.pull("acct", PATH, user="bob", client_id="right", version=0)
        assert got["activity"]["drafts"][0]["preview"] == AGENT.splitlines()[0]
        assert got["activity"]["saved"] == 0
        await push(doc, TEAM)
        # The daemon's tool completed between its preflight and the next pull.
        disk.files[PATH] = AGENT.encode()
        await turn.finish([PATH])
    assert disk.files[PATH] == BASE.encode() and doc.text == TEAM
    for user, cid in (("bob", "right"), ("ann", "left")):
        got = await live.pull("acct", PATH, user=user, client_id=cid, version=0)
        prop, = got["activity"]["proposals"]
        assert prop["name"] == "Apollo" and prop["editor"] == "ann"
        assert prop["line"] == 1 and not prop["ready"] and not got["activity"]["drafts"]
    with pytest.raises(live.LiveError) as blocked:
        await decide("apply", doc)
    assert blocked.value.status == 409 and doc.text == TEAM
    data = await decide("refresh", doc)
    assert data["proposed"] == COMBINED and data["shared"] == TEAM and data["saved"] == BASE
    assert data["proposal"]["ready"] and doc.text == TEAM
    await push(doc, TEAM + "// other work\n")
    with pytest.raises(live.LiveError):
        await decide("apply", doc, data["version"])
    with pytest.raises(live.LiveError):
        await decide("apply", doc)   # even substituting a fresh version doesn't suffice
    assert (await decide("refresh", doc))["proposed"] == COMBINED + "// other work\n"
    await decide("apply", doc)
    assert not doc.proposals and doc.log[-1]["who"] == "agent:main"
    assert doc.text == COMBINED + "// other work\n" and disk.files[PATH] == BASE.encode()
    await live.save("acct", PATH, user="bob", client_id="right")
    assert disk.files[PATH] == doc.text.encode() and doc.activity()["saved"] == doc.version


@pytest.mark.asyncio
async def test_inserted_lines_do_not_move_the_comparison_to_unrelated_source():
    disk, doc = await joined()
    async with live.AgentTurn("acct", "main", "Apollo") as turn:
        await turn.preview(PATH, AGENT)
        await push(doc, "// header\n" + TEAM)
        disk.files[PATH] = AGENT.encode()
        await turn.finish([PATH])
    first = await decide("inspect", doc)
    assert first["base_line"] == first["proposed_line"] == first["saved_line"] == 1
    assert first["proposal"]["line"] == 2
    assert first["proposal"]["preview"] == AGENT.splitlines()[0]
    await push(doc, "// new header\n" + doc.text)
    latest = await decide("refresh", doc)
    assert latest["proposal"]["line"] == latest["proposed_line"] == 3
    assert latest["proposal"]["preview"] == COMBINED.splitlines()[0]
    assert latest["proposed"] == "// new header\n// header\n" + COMBINED
    other = live._overlap(BASE, TEAM, "// agent header\n" + AGENT)
    assert other.incoming_line == 2 and other.line == 1


@pytest.mark.asyncio
async def test_discussion_is_not_repeated_on_every_keystroke():
    _, doc = await joined()

    async def watch(since, marker=None):
        return await live.pull("acct", PATH, user="bob", client_id="right",
                               version=since, seen_peers=marker)

    await live.review("acct", PATH, user="ann", client_id="left", action="message", message="first")
    start = await watch(0)
    assert start["activity"]["messages"][0]["text"] == "first"
    await push(doc, TEAM)
    typed = await watch(0, start["peers_sig"])
    assert typed["updates"] and "activity" not in typed
    await live.review("acct", PATH, user="ann", client_id="left", action="message", message="next")
    fresh = await watch(typed["version"], typed["peers_sig"])
    assert [m["text"] for m in fresh["activity"]["messages"]] == ["first", "next"]
    await live.save("acct", PATH, user="bob", client_id="right")
    assert (await watch(fresh["version"], fresh["peers_sig"]))["activity"]["saved"] == doc.version


@pytest.mark.asyncio
@pytest.mark.parametrize("keep", [True, False])
async def test_close_during_agent_write_settles_only_after_conflict_check(keep):
    disk, doc = await joined()
    await live.leave("acct", PATH, user="bob", client_id="right", save=False)
    async with live.AgentTurn("acct", "main", "Apollo") as turn:
        await turn.preview(PATH, AGENT)
        await push(doc, TEAM)
        disk.files[PATH] = AGENT.encode()
        assert not await live.flush(doc)
        await live.leave("acct", PATH, user="ann", client_id="left", save=keep)
        assert doc.text == TEAM and not doc.gone
        await turn.finish([PATH])
        assert PATH in turn.conflicts
    assert doc.gone and live.doc_for("acct", PATH) is None
    assert disk.files[PATH] == (TEAM if keep else BASE).encode()


@pytest.mark.asyncio
async def test_remote_agent_learns_its_write_was_held_without_sending_source(monkeypatch):
    from src import bus

    disk, doc = await joined()
    monkeypatch.setattr(live, "elsewhere", lambda: False)
    calls = []

    async def ask(channel, body, **kwargs):
        calls.append(body)
        return await live._heard(body, "worker")

    monkeypatch.setattr(bus, "ask", ask)
    async with live.FarAgentTurn("acct", "main", "Apollo") as turn:
        await push(doc, TEAM)
        disk.files[PATH] = AGENT.encode()
        await turn.finish([PATH])
    assert turn.conflicts and doc.text == TEAM and disk.files[PATH] == BASE.encode()
    assert "site.timeZone" not in json.dumps(calls) and len(doc.proposals) == 1


@pytest.mark.asyncio
async def test_same_token_refuses_to_guess_and_keep_does_not_write():
    disk, doc = await joined()
    async with live.AgentTurn("acct", "main", "Apollo") as turn:
        ours = BASE.replace("UTC", "PST")
        await push(doc, ours)
        with pytest.raises(live.LiveError):
            await turn.preview(PATH, AGENT)
    with pytest.raises(live.LiveError):
        await decide("refresh", doc)
    await decide("keep", doc)
    assert not doc.proposals and doc.text == ours and disk.files[PATH] == BASE.encode()


@pytest.mark.asyncio
async def test_idle_cursor_tracks_unicode_edits_and_a_stale_poll_cannot_move_it_back():
    _, doc = await joined()
    await live.pull("acct", PATH, user="bob", client_id="right", version=0, sel={"anchor": 5, "head": 6})
    await push(doc, "🌙 " + BASE)
    await live.pull("acct", PATH, user="bob", client_id="right", version=0, sel={"anchor": 5, "head": 6})
    assert doc.peers["right"].sel == {"anchor": 8, "head": 9, "version": 1}


def test_shared_review_checks_roles_and_the_session_each_time(world):
    got = shared(world, files={"card.ts": BASE})
    give(world, got["id"], name="bob", role="editor")
    give(world, got["id"], name="carol", role="viewer")

    def call(user, verb="review", **extra):
        body = {"project": got["path"], "path": "card.ts", "client": user + "-tab", **extra}
        return world.client.post("/api/code/live/" + verb, headers=as_(user), json=body)

    for name in ("ada", "bob", "carol"):
        assert call(name, "join", autosave=False).status_code == 200
    assert call("carol", action="inspect").json()["saved"] == BASE
    assert call("bob", action="message", message="<hello>").status_code == 200
    assert call("ada", "pull", version=0).json()["activity"]["messages"][0]["author"] == "bob"
    assert call("ada", action="message", message="x" * 1001).status_code == 400
    assert call("bob", action="message", message="test", client="ada-tab").status_code == 409
    for action in ("message", "refresh", "keep", "apply"):
        assert call("carol", action=action, message="x", version=0).status_code == 403
    assert Path(got["path"], "card.ts").read_text() == BASE


@pytest.mark.parametrize("tool, arguments", [
    ("edit_file", {"old_string": "'UTC'", "new_string": "site.timeZone"}),
    ("write_file", {"content": AGENT}),
])
def test_real_tool_cannot_write_past_an_earlier_read(code, tool, arguments):
    from src.agent_tools.workstation_tools import run_in_workstation

    path = "passCard.ts"
    root = _project("ann", {path: BASE})

    def api(verb, **kwargs):
        response = _live(code.client, "ann", verb, root, path, "left", **kwargs)
        assert response.status_code == 200, response.text
        return response.json()

    def run(which, **kwargs):
        _, result = asyncio.run(run_in_workstation(
            which, json.dumps({"path": path, **kwargs}), owner="ann",
            session_id="read-before-" + tool, workspace=root))
        return result

    api("join", autosave=False)
    assert not run("read_file").get("error")
    assert api("push", version=0, updates=change(BASE, TEAM))["ok"]
    refused = run(tool, **arguments)
    assert refused["exit_code"] == 1 and "proposal" in refused["error"], refused
    held, = api("pull", version=0, wait_ms=0)["activity"]["proposals"]
    review = api("review", action="inspect", proposal=held["id"])
    assert review["base"] == BASE and review["proposed"] == AGENT
    assert review["shared"] == review["saved"] == TEAM
    assert run(tool, **arguments)["exit_code"] == 1
    api("review", action="keep", proposal=held["id"], version=review["version"])
    assert api("review", action="inspect")["shared"] == TEAM


def test_identical_insertions_are_counted_once_even_with_extra_agent_work():
    mine = "before\n" + BASE
    proposed = mine + "after\n"
    assert live._overlap(BASE, mine, proposed) is None
    assert live.apply_edits(mine, live.merge3(BASE, mine, proposed)) == proposed
