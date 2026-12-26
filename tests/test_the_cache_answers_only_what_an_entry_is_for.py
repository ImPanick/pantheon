# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2942`: an entry of the reasoning cache answers only a request its own
condition covers, and only for a person who chose Live.

Two requests an embedding calls near twins can ask opposite things. An entry
carried a sentence saying what it answers (`applies_when`), and nothing read it:
a match and three agreements were enough, and Automatic, everyone's default,
answered in the model's place. The target model is now asked about that sentence
before an entry answers or is compared, and Automatic only learns and checks.

Runs the real gate, matching, store, sandbox and invoke; only the models and the
embedding are stand-ins.
"""
import asyncio
import json

import pytest

from src.reasoning_cache import builder, gate, invoke, roles, store
from tests.helpers.apollo_db import apollo_db  # noqa: F401  (fixture)

CODE = ("def solve(p):\n"
        "    return {'the final reply': 'Unpaid: invoices 4 and 9.'}\n")
COVERS = "asks which invoices are unpaid"
MODEL_TURN = [f"data: {json.dumps({'delta': 'The model answered this one itself.'})}\n\n",
              "data: [DONE]\n\n"]


class Target:
    """The small model: says YES to requests in `yes`, and keeps what it was asked."""

    def __init__(self, *yes, says="YES"):
        self.yes, self.says, self.asked = yes, says, []

    async def __call__(self, role, owner, messages, **kw):
        prompt = messages[-1]["content"]
        if messages[0]["content"] != invoke.APPLIES_SYSTEM:
            return "AGREE"
        self.asked.append(prompt)
        new = prompt.split("The new request:\n")[1].split("\n\n")[0]
        return self.says if new in self.yes else "NO"


@pytest.fixture
def cache(apollo_db, monkeypatch):
    monkeypatch.setattr(roles, "mode_for", lambda owner: "live")
    monkeypatch.setattr(roles, "embed", lambda text: ([1.0, 0.0], "e1"))   # all near twins
    monkeypatch.setattr(roles, "model_name", lambda role, owner: "small")
    monkeypatch.setattr(roles, "all_local", lambda owner: True)

    def entry(applies_when=COVERS, request="which invoices are unpaid", tools=("read_file",)):
        db = apollo_db()
        made = store.add_entry(
            db, "ada", "chat", applies_when=applies_when, request=request, answer="x" * 30,
            embedding=[1.0, 0.0], parameters=[], code=CODE, root="solve", tools=list(tools),
            source_tokens=500, embedder="e1", target_model="small")
        for _ in range(3):
            store.record_shadow(db, "ada", made, True, 3)
        return made

    return entry


def _ask(*said, target, monkeypatch):
    monkeypatch.setattr(roles, "call", target)
    messages = [{"role": "user" if i % 2 == len(said[:-1]) % 2 else "assistant", "content": text}
                for i, text in enumerate(said)]

    async def run():
        for chunk in MODEL_TURN:
            yield chunk

    async def go():
        return [c async for c in gate.around(run(), owner="ada", scope="chat", messages=messages)]

    return "".join(json.loads(c[6:]).get("delta", "") for c in asyncio.run(go())
                   if c.startswith("data: {"))


@pytest.mark.parametrize("request_", [
    "which invoices are not unpaid",
    "which invoices are unpaid, as a table with the amounts",
    "which invoices were unpaid in March",
])
def test_a_near_twin_that_asks_something_else_goes_to_the_model(cache, monkeypatch, request_):
    cache()
    target = Target("which invoices are unpaid?")
    assert _ask(request_, target=target, monkeypatch=monkeypatch).startswith("The model answered")
    assert COVERS in target.asked[0] and request_ in target.asked[0]


def test_a_request_the_condition_covers_is_answered(cache, monkeypatch):
    cache()
    target = Target("unpaid invoices, which are they")
    assert _ask("unpaid invoices, which are they", target=target,
                monkeypatch=monkeypatch) == "Unpaid: invoices 4 and 9."


def test_the_same_words_need_no_second_look(cache, monkeypatch):
    cache()
    target = Target()
    assert _ask("which  invoices are unpaid", target=target,
                monkeypatch=monkeypatch) == "Unpaid: invoices 4 and 9."
    assert target.asked == []


def test_the_same_words_inside_a_conversation_are_looked_at_with_it(cache, monkeypatch):
    cache()
    target = Target()
    said = _ask("Here are Globex's books.", "Read them.", "which invoices are unpaid",
                target=target, monkeypatch=monkeypatch)
    assert said.startswith("The model answered")
    assert "Globex's books" in target.asked[0] and "Read them." in target.asked[0]


def test_an_answer_that_is_never_looked_up_is_asked_about_every_time(cache, monkeypatch):
    """"What day is it today?" is the same words tomorrow."""
    cache(tools=(), applies_when="asks what day it is", request="what day is it today")
    target = Target()
    assert _ask("what day is it today", target=target, monkeypatch=monkeypatch).startswith("The model")
    asked = target.asked[0]
    assert "was written on 20" in asked and "Today is" in asked and "can change with time" in asked


@pytest.mark.parametrize("says", ["YES", "yes.", "**YES**", "YES!", "Answer: YES", "<think>Same thing.</think>\nYES"])
def test_a_yes_said_another_way_is_one(cache, monkeypatch, says):
    cache()
    target = Target("unpaid ones?", says=says)
    assert _ask("unpaid ones?", target=target, monkeypatch=monkeypatch).startswith("Unpaid:")


def test_a_model_that_must_reason_has_room_to_say_yes(cache, monkeypatch):
    cache()
    given = []

    async def call(role, owner, messages, max_tokens=0, **kw):
        given.append(max_tokens)
        return "YES" if max_tokens >= 300 else ""
    assert _ask("unpaid ones?", target=call, monkeypatch=monkeypatch).startswith("Unpaid:"), given


@pytest.mark.parametrize("says", ["", "NO", "I think YES", "Maybe", "{}", "Yesterday", "<think>YES</think>NO", "<think>YES"])
def test_anything_but_a_plain_yes_is_a_no(cache, monkeypatch, says):
    cache()
    target = Target("unpaid ones?", says=says)
    assert _ask("unpaid ones?", target=target, monkeypatch=monkeypatch).startswith("The model")


def test_an_entry_that_says_nothing_about_itself_never_answers(cache, monkeypatch):
    cache(applies_when="")
    assert _ask("which invoices are unpaid", target=Target("which invoices are unpaid"),
                monkeypatch=monkeypatch).startswith("The model answered")


def test_automatic_leaves_the_answering_to_the_model(cache, monkeypatch):
    cache()
    monkeypatch.setattr(roles, "mode_for", lambda owner: "auto")
    assert roles.effective_mode("ada") == "shadow"
    assert _ask("which invoices are unpaid", target=Target("which invoices are unpaid"),
                monkeypatch=monkeypatch).startswith("The model answered")


def test_a_request_the_entry_is_not_for_counts_neither_way(cache, monkeypatch, apollo_db):
    """Checking beside the model: no verdict, so no agreement earned and none lost."""
    made = cache()
    monkeypatch.setattr(roles, "call", Target())
    entry = store.best_match(apollo_db(), "ada", "chat", [1.0, 0.0], 0.5)[0]
    before = (entry["agreements"], entry["disagreements"], entry["status"])

    async def quiet(*a, **k):
        return None

    monkeypatch.setattr("src.interactive_gate.wait_for_interactive_quiet", quiet)
    asyncio.run(gate._shadow("ada", entry, "which invoices are not unpaid", "None.", None, None, False))
    after = store.best_match(apollo_db(), "ada", "chat", [1.0, 0.0], 0.5)[0]
    assert after["id"] == made
    assert (after["agreements"], after["disagreements"], after["status"]) == before


def test_an_entry_whose_condition_misses_its_own_request_is_not_kept(monkeypatch):
    monkeypatch.setattr(roles, "call", Target())
    t = builder.Transcript(request="which invoices are unpaid", answer="Unpaid: invoices 4 and 9.",
                           finished_cleanly=True)
    why = asyncio.run(builder._check("ada", t, [], CODE, [], "asks about the weather"))
    assert "applies_when" in why
    monkeypatch.setattr(roles, "call", Target("which invoices are unpaid"))
    assert asyncio.run(builder._check("ada", t, [], CODE, [], COVERS)) is None
