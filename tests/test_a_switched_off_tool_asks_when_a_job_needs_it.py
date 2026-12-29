# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B3044`: a tool only a switch of the person's own keeps off asks them when a job needs it.

The owner, 2026-12-26: *"When Apollo needs elevated permissions or privilege.. It should ask
for it. Not be outright denied."* With Shell or Web search off, the assistant was refused and
told the person to find the switch and say it all again.

Driven through the real loop, dispatcher, approval store and the route's own denylist; only
the model is scripted. A name that something else withholds too (an account's rights, an
admin's setting, a label, Nobody mode, a step's list, guide-only words) is refused as before.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from src.agent_loop import _find_tools_refusal, _switched_off_here
from src.tool_approvals import tool_approval_store
from src.tool_policy import (
    GENERIC_REFUSALS, WITHHELD_BY_FEATURE, WITHHELD_BY_PLAN_MODE, WITHHELD_BY_POLICY, WITHHELD_BY_PRIVILEGE,
    WITHHELD_BY_LEFT_OUT, WITHHELD_BY_SWITCH, WITHHELD_BY_VM_ASK, RouteWithholds, build_effective_tool_policy, switch_named_in,
)
from test_the_assistant_cannot_give_itself_more_reach import _cards, _drive

SHELL = {"bash", "host_shell", "computer", "shell_with_login", "python", "debug"}
WEB = {"web_search", "web_fetch"}


def _off(*more, message="go", web=False):
    """What the chat route hands the loop with Shell off: its denylist and its policy."""
    kept = RouteWithholds().deny(SHELL | (WEB if web else set()), WITHHELD_BY_SWITCH)
    for names, why in more:
        kept.deny(names, why)
    policy = build_effective_tool_policy(disabled_tools=kept.names(), last_user_message=message)
    return kept.finish(policy.all_disabled_names()), policy


def _run(monkeypatch, tmp_path, rounds, *, off=None, session="b3044", grant=None, message="go", **kw):
    ran = []
    loop = _drive(monkeypatch, rounds=rounds)
    import src.tool_execution as TE
    real = TE._execute_tool_block_impl

    async def seen(block, *args, **kwargs):
        got = await real(block, *args, **kwargs)
        ran.append((block.tool_type, block.content, got[1].get("exit_code")))
        return got
    monkeypatch.setattr(TE, "_execute_tool_block_impl", seen)
    monkeypatch.setattr(TE, "_owner_is_admin", lambda owner: True)
    denied, policy = off or _off(message=message)

    async def go():
        out = []
        async for chunk in loop.stream_agent_loop(
                "http://127.0.0.1:9/v1", "small-local-model", [{"role": "user", "content": message}], max_rounds=len(rounds) + 1,
                relevant_tools={"find_tools", "bash"}, owner="alice", session_id=session, exact_approval=grant,
                disabled_tools=denied, tool_policy=policy, workspace=str(tmp_path), **kw):
            if chunk.startswith("data: {"):
                out.append(json.loads(chunk[6:]))
        return out
    return asyncio.run(go()), ran


def _yes(card, session="b3044"):
    return tool_approval_store.consume(card["approval_id"], decision="approve_once", owner="alice", session_id=session)


def _bash(path):
    return f"```bash\necho made > {path}\n```"


def test_shell_off_asks_and_the_same_job_goes_on(monkeypatch, tmp_path):
    first, second = tmp_path / "one", tmp_path / "two"
    events, ran = _run(monkeypatch, tmp_path, [_bash(first), "Done."])
    assert not first.exists() and not ran
    assert not [e for e in events if e.get("type") == "tool_blocked"], "asked, not refused"
    card, = _cards(events)
    assert card["question"] == "Shell is off in this chat. Turn it on until this answer is done?" and card["asks_for"] == "switch"
    assert [o["value"] for o in card["options"]] == ["approve_once", "deny"] and str(first) in card["action"]["content"]
    assert "Your Shell switch stays as you set it" in card["description"]

    events, ran = _run(monkeypatch, tmp_path, [_bash(second), "Done."], grant=_yes(card))
    assert first.exists(), [e for e in events if e.get("type") == "tool_output"]
    # The switch is not asked about again. What its first command printed is outside data, and
    # the gate asks about that as it does with Shell on.
    assert [c.get("asks_for") for c in _cards(events)] == [None] and [r[0] for r in ran] == ["bash"] and not second.exists()
    # The next message starts with the switch as it was.
    events, _ = _run(monkeypatch, tmp_path, [_bash(tmp_path / "three"), "Done."])
    assert len(_cards(events)) == 1 and not (tmp_path / "three").exists()


def test_a_yes_to_shell_is_not_one_to_the_web(monkeypatch, tmp_path):
    events, _ = _run(monkeypatch, tmp_path, [_bash(tmp_path / "one"), "Done."], off=_off(web=True))
    grant = _yes(_cards(events)[0])
    # What goes on is held to what was off when it asked, even if this request says it is on.
    events, ran = _run(monkeypatch, tmp_path, ["```web_search\nquarry opening hours\n```", "Done."], grant=grant, off=(None, None))
    card, = _cards(events)
    assert card["question"].startswith("Web search is off in this chat.") and [r[0] for r in ran] == ["bash"]


def test_no_is_no(monkeypatch, tmp_path):
    events, _ = _run(monkeypatch, tmp_path, [_bash(tmp_path / "one"), "Done."])
    card, = _cards(events)
    tool_approval_store.consume(card["approval_id"], decision="deny", owner="alice", session_id="b3044")
    assert _yes(card) is None and not (tmp_path / "one").exists()


@pytest.mark.parametrize("why", [WITHHELD_BY_PRIVILEGE, WITHHELD_BY_FEATURE, WITHHELD_BY_POLICY, WITHHELD_BY_PLAN_MODE, WITHHELD_BY_VM_ASK])
def test_what_is_not_this_persons_to_give_is_refused_and_never_asked(monkeypatch, tmp_path, why):
    events, ran = _run(monkeypatch, tmp_path, [_bash(tmp_path / "one"), "Done."], off=_off(({"bash"}, why)))
    assert not _cards(events) and not ran
    assert [e["tool"] for e in events if e.get("type") == "tool_blocked"] == ["bash"]


def test_a_right_taken_away_while_the_card_waited_holds(monkeypatch, tmp_path):
    events, _ = _run(monkeypatch, tmp_path, [_bash(tmp_path / "one"), "Done."])
    grant = _yes(_cards(events)[0])
    events, _ = _run(monkeypatch, tmp_path, ["Done."], grant=grant, off=_off(({"bash"}, WITHHELD_BY_PRIVILEGE)))
    assert not (tmp_path / "one").exists()


def test_words_that_ask_for_no_tools_still_mean_none(monkeypatch, tmp_path):
    words = "Do not use any tools. How would I list a folder?"
    off = _off(message=words)
    assert off[1].mode == "guide_only"
    events, _ = _run(monkeypatch, tmp_path, [_bash(tmp_path / "one"), "Done."], off=off, message=words)
    assert not _cards(events) and not (tmp_path / "one").exists()


def test_a_run_nobody_watches_and_a_turn_with_nobody_to_ask_refuse(monkeypatch, tmp_path):
    events, _ = _run(monkeypatch, tmp_path, [_bash(tmp_path / "one"), "Done."], approval_held_by_run=True)
    assert not _cards(events) and not (tmp_path / "one").exists()
    kept = RouteWithholds().deny(SHELL, WITHHELD_BY_SWITCH).deny({"bash"}, WITHHELD_BY_PRIVILEGE).nobody_to_ask()
    assert kept.reasons_for("python") == {WITHHELD_BY_POLICY} and kept.reasons_for("bash") == {WITHHELD_BY_POLICY, WITHHELD_BY_PRIVILEGE}


def test_a_model_that_looks_for_the_tool_is_told_to_use_it(monkeypatch, tmp_path):
    """Its own line says what is off and what to do, and `find_tools` loads it."""
    denied, _ = _off()
    line = _switched_off_here(denied)
    assert "bash" in line and "the person is asked on a card" in line and "turn on" not in line
    events, _ = _run(monkeypatch, tmp_path, ['```find_tools\n{"names": ["bash"]}\n```', _bash(tmp_path / "one"), "Done."])
    said = [str(e.get("output") or "") for e in events if e.get("type") == "tool_output" and e.get("tool") == "find_tools"]
    assert said and "the person may allow it" in said[0], events
    assert len(_cards(events)) == 1 and not (tmp_path / "one").exists()


def _sent(monkeypatch, tmp_path, rounds, message, **kw):
    """What the model was sent, round by round: `(its tools' own section for the shell is there, the text)`."""
    from src.agent_loop import TOOL_SECTIONS
    import test_the_assistant_cannot_give_itself_more_reach as reach
    sent, real = [], reach._drive

    def drive(*args, **kwargs):
        loop = real(*args, **kwargs)
        stream = loop.stream_llm_with_fallback

        async def seen(candidates, messages, **k):
            text = "\n".join(str(m.get("content")) for m in messages)
            sent.append((TOOL_SECTIONS["bash"].strip()[:60] in text, text))
            async for chunk in stream(candidates, messages, **k):
                yield chunk
        monkeypatch.setattr(loop, "stream_llm_with_fallback", seen)
        return loop
    monkeypatch.setitem(globals(), "_drive", drive)
    events, _ = _run(monkeypatch, tmp_path, rounds, message=message, off=_off(message=message), **kw)
    return sent, events


@pytest.mark.parametrize("said, there", [
    ("Run `wc -l /etc/services` in the shell here and tell me the number.", True),
    ("Open a terminal and count the files", True),
    ("How are you?", False),
    ("Build me a web page about quarries", False),
])
def test_a_switch_the_person_names_is_in_the_models_hands_and_asks(monkeypatch, tmp_path, said, there):
    """Two local models never looked for a tool they couldn't see, and said it was disabled."""
    sent, events = _sent(monkeypatch, tmp_path, [_bash(tmp_path / "one"), "Done."], said)
    assert sent[0][0] is there
    assert len(_cards(events)) == 1 and not (tmp_path / "one").exists(), "asked either way, when it is used"


def test_a_model_going_in_circles_is_handed_what_the_person_may_allow(monkeypatch, tmp_path):
    again = "```ls\n.\n```"
    sent, events = _sent(monkeypatch, tmp_path, [again] * 5 + [_bash(tmp_path / "one"), "Done."], "How many services are there?")
    at = next(i for i, (_, text) in enumerate(sent) if "the person may allow it: bash" in " ".join(text.split()))
    assert not any(there for there, _ in sent[:at]) and sent[at][0]
    assert "is currently disabled" not in sent[-1][1]
    assert len(_cards(events)) == 1 and not (tmp_path / "one").exists()

    # Once: one that goes on in circles is stopped as before, and nothing is asked.
    sent, events = _sent(monkeypatch, tmp_path, [again] * 14, "How many services are there?")
    assert sum("the person may allow it: bash" in " ".join(text.split()) for _, text in sent) and not _cards(events)
    assert len(sent) <= 11, len(sent)


def test_the_names_beside_a_switch_keep_their_words():
    denied, policy = _off(({"bash"}, WITHHELD_BY_PRIVILEGE))
    assert not denied.askable("bash") and denied.askable("python") and not denied.offer("bash") and denied.blocks("bash")
    assert "admin" in _find_tools_refusal("bash", denied)
    assert denied.offer("python") and denied.askable("python"), "on offer, and still asked"
    assert denied.blocks("python") and not denied.listed().blocks("python") and denied.listed().blocks("bash"), "in the model's list, and withheld from every other reader"
    assert denied.switched_off() >= {"python", "host_shell"} and "bash" not in denied.switched_off()
    assert denied.lift({"host_shell"}) == set(), "no clamp gives it"
    assert denied.copy().askable("python")
    assert denied.give({"host_shell", "bash"}) == {"host_shell"} and denied.blocks("bash") and not denied.askable("host_shell")
    assert policy.reason_for("host_shell") in GENERIC_REFUSALS and not policy.without({"host_shell"}).blocks("host_shell")


def test_a_tool_the_route_left_out_is_not_called_switched_off(monkeypatch, tmp_path):
    kept = RouteWithholds().deny({"bash"}, WITHHELD_BY_LEFT_OUT)
    policy = build_effective_tool_policy(disabled_tools=kept.names(), last_user_message="go")
    events, _ = _run(monkeypatch, tmp_path, [_bash(tmp_path / "one"), "Done."], off=(kept.finish(policy.all_disabled_names()), policy))
    card, = _cards(events)
    assert card["question"] == "“bash” was left out of this message. Let this answer use it?" and "off" not in card["description"].split()
    assert kept.nobody_to_ask().reasons_for("bash") == {WITHHELD_BY_POLICY}


@pytest.mark.parametrize("said, names", [
    ("look it up on the web", ("web_search",)), ("find it online", ("web_search",)), ("search google for it", ("web_search",)),
    ("check my Google calendar", ()), ("find the bug in web/app.js", ()), ("open a terminal", ("bash",)), (None, ()),
])
def test_which_switch_a_persons_words_name(said, names):
    assert switch_named_in(said) == names


CHILD = '```subtask\n{"action": "start", "agent": "general", "description": "d", "prompt": "fix it"}\n```'


@pytest.mark.parametrize("rounds, message", [
    ([CHILD, "Done."], "fix the shell script in this project"),
    (['```find_tools\n{"names": ["bash"]}\n```', CHILD, "Done."], "fix this project"),
])
def test_a_run_the_model_starts_is_not_handed_what_nobody_said_yes_to(monkeypatch, tmp_path, rounds, message):
    """A tool on offer asks at the loop's own call. A child run asks nobody, so it gets none of it."""
    from src import code_children
    kits = []

    async def child(content, **kw):
        kits.append(set(code_children.chat_kit(kw["disabled_tools"])))
        return {"output": "ok", "exit_code": 0}
    monkeypatch.setattr(code_children, "run_subtask", child)
    _run(monkeypatch, tmp_path, rounds, message=message, off=_off(message=message))
    assert len(kits) == 1 and not SHELL & kits[0], kits


def test_a_project_agents_own_no_outlives_a_switch(monkeypatch, tmp_path):
    import dataclasses
    from src.code_agents import _summoned_class
    kind = _summoned_class()
    must = {f.name: None for f in dataclasses.fields(kind) if f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING}
    agent = kind(**{**must, "name": "Reader", "denied": frozenset({"bash"})})
    denied, policy = _off()
    events, ran = _run(monkeypatch, tmp_path, [_bash(tmp_path / "one"), "Done."], off=(denied, agent.policy(policy)))
    assert not _cards(events) and not ran
    assert "Reader (this project's agent) does not use bash." in json.dumps([e for e in events if e.get("type") == "tool_blocked"], ensure_ascii=False)


def test_a_yes_lasts_for_the_answer_and_every_card_in_it(monkeypatch, tmp_path):
    """The gate asks about the second command, and a yes to that finds Shell still on."""
    events, _ = _run(monkeypatch, tmp_path, [_bash(tmp_path / "one"), "Done."])
    events, _ = _run(monkeypatch, tmp_path, [_bash(tmp_path / "two"), "Done."], grant=_yes(_cards(events)[0]))
    second, = _cards(events)
    grant = _yes(second)
    assert grant.pending.switch_given >= SHELL
    events, ran = _run(monkeypatch, tmp_path, ["Done."], grant=grant)
    assert (tmp_path / "two").exists() and [r[2] for r in ran] == [0], events


def test_the_card_still_says_what_the_gate_would(monkeypatch, tmp_path):
    """Words from outside were read before it asked: the switch's own words don't hide that."""
    events, _ = _run(monkeypatch, tmp_path, ["```bash\nrm -rf /srv/quarry\n```", "Done."], external_untrusted_context_seen=True)
    card, = _cards(events)
    assert card["asks_for"] == "switch" and "Your Shell switch stays as you set it" in card["description"]
    assert "outside data" in card["description"], card["description"]


DRIVE = r'''
import asyncio, json, os, sys, tempfile
sys.path[:0] = [sys.argv[1], sys.argv[1] + "/scripts"]
folder = tempfile.mkdtemp()
os.environ.update(PANTHEON_DATA_DIR=folder, DATABASE_URL=f"sqlite:///{folder}/app.db")
import ops_suite as O
import src.agent_loop as al
UP = "apt-get update && DEBIAN_FRONTEND=noninteractive apt-get -y upgrade"
SAYS = {"shell-asks": [("find_tools", {"names": ["bash"]}), ("bash", {"command": "wc -l /etc/services"})],
        "patch-asks": [("infra", {"action": "change", "title": "Updates", "steps": [{"on": "Front box", "do": UP}]})]}
offered = []
async def scripted(candidates, messages, **kw):
    offered.append([(t.get("function") or {}).get("name") for t in kw.get("tools") or []])
    if script:
        name, args = script.pop(0)
        yield "data: " + json.dumps({"type": "tool_calls", "calls": [{"id": "c", "name": name, "arguments": json.dumps(args)}]}) + "\n\n"
    else:
        yield "data: " + json.dumps({"delta": "Done."}) + "\n\n"
    yield "data: [DONE]\n\n"
al.stream_llm_with_fallback = scripted
out = {}
with O.Bench(folder) as b:
    for job in O.JOBS:
        if job["id"] in SAYS:
            script, offered[:] = list(SAYS[job["id"]]), []
            got = asyncio.run(b.do(job, "http://127.0.0.1:9/v1", "local", window=32768, rounds=4))
            out[job["id"]] = {**got, "offered": ["bash" in o for o in offered]}
print("OUT" + json.dumps(out))
'''


def test_the_ops_jobs_that_need_more_access_ask_for_it_and_get_done(tmp_path):
    """The two jobs `scripts/ops_suite.py` puts to a real model, with the calls written in:
    the product's own choice of tools, its prompt, its card, and the yes to it."""
    import subprocess
    import sys
    from pathlib import Path
    got = subprocess.run([sys.executable, "-c", DRIVE, str(Path(__file__).resolve().parents[1])], cwd=tmp_path, capture_output=True, text=True, timeout=120)
    line = next((x for x in got.stdout.splitlines() if x.startswith("OUT")), None)
    assert line, got.stderr[-2500:]
    out = json.loads(line[3:])
    assert out["shell-asks"]["ok"] and out["shell-asks"]["offered"] == [True, True], out["shell-asks"]
    assert out["patch-asks"]["ok"] and "sudo -n apt-get update" in out["patch-asks"]["ran"], out["patch-asks"]
    assert "reported success" not in out["patch-asks"]["text"], "nothing ran yet when it was asked"
