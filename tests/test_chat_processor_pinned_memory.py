# SPDX-License-Identifier: AGPL-3.0-or-later
from types import SimpleNamespace
from pathlib import Path

from src.chat_processor import ChatProcessor


class _Memory:
    def __init__(self, rows):
        self.rows = rows
        self.incremented = []

    def load(self, owner=None):
        return list(self.rows)

    def increment_uses(self, ids):
        self.incremented.extend(ids)


class _Docs:
    rag_manager = None


def _context_text(preface):
    return "\n".join(m.get("content", "") for m in preface)


def _processor(rows):
    return ChatProcessor(memory_manager=_Memory(rows), personal_docs_manager=_Docs())


def test_pinned_memory_does_not_inject_every_unrelated_fact():
    rows = [
        {
            "id": "identity",
            "text": "User's name is Felix.",
            "category": "identity",
            "pinned": True,
            "timestamp": 3,
        },
        {
            "id": "party",
            "text": "User is planning a birthday party with sack races.",
            "category": "fact",
            "pinned": True,
            "timestamp": 2,
        },
        {
            "id": "coffee",
            "text": "User likes dark roast coffee.",
            "category": "preference",
            "pinned": True,
            "timestamp": 1,
        },
    ]

    preface, _, _ = _processor(rows).build_context_preface(
        message="Explain how Python decorators work",
        session=SimpleNamespace(),
        use_rag=False,
        use_memory=True,
    )

    text = _context_text(preface)
    assert "User's name is Felix." in text
    assert "birthday party with sack races" not in text
    assert "dark roast coffee" not in text


def test_relevant_pinned_memory_is_still_injected():
    rows = [
        {
            "id": "coffee",
            "text": "User likes dark roast coffee.",
            "category": "preference",
            "pinned": True,
            "timestamp": 1,
        },
        {
            "id": "party",
            "text": "User is planning a birthday party with sack races.",
            "category": "fact",
            "pinned": True,
            "timestamp": 2,
        },
    ]

    preface, _, _ = _processor(rows).build_context_preface(
        message="likes coffee roast",
        session=SimpleNamespace(),
        use_rag=False,
        use_memory=True,
    )

    text = _context_text(preface)
    assert "User likes dark roast coffee." in text
    assert "birthday party with sack races" not in text


def test_pinned_memory_injection_is_capped_at_five():
    rows = [
        {
            "id": f"identity-{idx}",
            "text": f"User identity fact {idx} email marker.",
            "category": "identity",
            "pinned": True,
            "timestamp": idx,
        }
        for idx in range(10)
    ]

    processor = _processor(rows)
    processor.build_context_preface(
        message="Who is the user?",
        session=SimpleNamespace(),
        use_rag=False,
        use_memory=True,
    )

    assert len(processor._last_used_memories) == 5


def test_total_memory_injection_is_capped_at_five_across_pinned_and_recalled():
    rows = [
        {
            "id": f"identity-{idx}",
            "text": f"User identity fact {idx} email marker.",
            "category": "identity",
            "pinned": True,
            "timestamp": idx,
        }
        for idx in range(4)
    ]
    rows.extend([
        {
            "id": f"coffee-{idx}",
            "text": f"User likes coffee roast {idx}.",
            "category": "preference",
            "pinned": False,
            "timestamp": idx,
        }
        for idx in range(6)
    ])

    processor = _processor(rows)
    processor.build_context_preface(
        message="likes coffee roast",
        session=SimpleNamespace(),
        use_rag=False,
        use_memory=True,
    )

    assert len(processor._last_used_memories) <= 5
    assert sum(1 for m in processor._last_used_memories if m["type"] == "pinned") == 4


# ----------------------------------------------------------------------
# Every model is told how Pantheon draws its reply (`MARKDOWN_RULES`).
#
# The owner's chat, 2026-12-08: a local model glued its language tag to the code
# and dropped every line break, so its pytest file read as prose. Told how to
# fence code, the same model wrote it cleanly. The rule now rides with every
# turn, whichever model or mode serves it:
#
#   * chat mode: `ChatProcessor.build_context_preface` adds it as a static
#     system message (`#2927`: system messages stay static strings);
#   * agent mode, Apollo and code: `agent_loop._build_system_prompt` adds it
#     to the agent's own prompt, once, even when the preface already carried it.

from src.agent_loop import _build_system_prompt  # noqa: E402
from src.chat_formatting import MARKDOWN_HEADING, MARKDOWN_RULES, has_markdown_rules  # noqa: E402


def _bare_preface():
    preface, _, _ = _processor([]).build_context_preface(
        message="write me a pytest file", session=SimpleNamespace(),
        use_rag=False, use_memory=False)
    return preface


def _rules_count(messages):
    return sum(str(m.get("content", "")).count(MARKDOWN_HEADING) for m in messages)


def test_the_rules_say_what_fixed_the_owners_reply():
    for must in ("fenced code block", "alone on a line", "line break",
                 "~~~", "four backticks", "```mermaid", "$$"):
        assert must in MARKDOWN_RULES, must


def test_the_rules_teach_charts_folds_and_keys_as_the_renderer_draws_them():
    import re
    for must in ("```chart", '"series"', '"labels"', "[!NOTE]-", "<kbd>", "<sub>", "<sup>",
                 "timeline", "mindmap"):
        assert must in MARKDOWN_RULES, must
    # Every chart type the rules name is one `markdown/charts.js` draws.
    js = (Path(__file__).resolve().parents[1] / "static/js/markdown/charts.js").read_text()
    drawn = set(re.findall(r"'(\w+)'", re.search(r"CHART_TYPES = new Set\(\[([^\]]+)\]", js).group(1)))
    line = next(l for l in MARKDOWN_RULES.splitlines() if l.startswith("- Charts:"))
    named = {t for t in ("bar", "line", "area", "pie", "donut", "scatter", "radar", "histogram") if t in line}
    assert named == drawn, (named, drawn)


def test_chat_mode_carries_the_rules_once_as_a_static_system_message():
    preface = _bare_preface()
    rules = [m for m in preface if m.get("content") == MARKDOWN_RULES]
    assert len(rules) == 1 and rules[0]["role"] == "system"
    assert _rules_count(preface) == 1
    assert has_markdown_rules(preface)


def test_agent_mode_carries_the_rules_once():
    msgs, _ = _build_system_prompt([{"role": "user", "content": "write a script"}], "m", None, None)
    assert _rules_count(msgs) == 1


def test_agent_mode_does_not_repeat_rules_the_preface_already_gave():
    msgs, _ = _build_system_prompt(_bare_preface() + [{"role": "user", "content": "write a script"}],
                                   "m", None, None)
    assert _rules_count(msgs) == 1


def test_the_rules_are_the_same_text_every_turn():
    assert [m["content"] for m in _bare_preface() if m.get("content") == MARKDOWN_RULES] == \
           [m["content"] for m in _bare_preface() if m.get("content") == MARKDOWN_RULES]
