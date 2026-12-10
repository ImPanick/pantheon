# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2471`. Two faults in the repair of a tool history before it goes to a provider.

1. A call whose answers were all trimmed away is kept as plain text only when
   it has text, and that was asked as `(content or "").strip()`: a message
   whose content is a list of parts (an image the model was shown) raised
   `AttributeError` and lost the turn, in `src.llm_core._sanitize_llm_messages`
   and `src.context_compactor._sanitize_tool_messages` alike.
2. The model's words and the calls they led to, saved as two assistant turns,
   went out as two assistant turns in a row, which strict chat templates refuse.
   They now go back as the one turn the model wrote, unless either carries
   reasoning (`B1797` sends it per turn) or the first is Pantheon's own
   boundary sentence.

And the repair is a fixed point: run on its own output it changes nothing.
Odysseus fixed the same two faults in `34e4666f` (#6476); this is Pantheon's
own repair, on its own sanitizer.
"""
import copy

from src.context_compactor import _sanitize_tool_messages
from src.llm_core import _REFERENCE_CONTEXT_BOUNDARY, _sanitize_llm_messages

IMAGE = [{"type": "text", "text": "look"},
         {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]


def _call(cid, name="bash"):
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": "{}"}}


def test_an_unanswered_call_with_image_parts_keeps_its_parts():
    msgs = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": IMAGE, "tool_calls": [_call("a")]},
        {"role": "user", "content": "next"},
    ]
    out = _sanitize_llm_messages(msgs)
    assistant = [m for m in out if m["role"] == "assistant"]
    assert assistant == [{"role": "assistant", "content": IMAGE}]


def test_the_compactor_keeps_image_parts_of_an_unanswered_call():
    msgs = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": IMAGE, "tool_calls": [_call("a")]},
    ]
    out = _sanitize_tool_messages(msgs)
    assert out[-1] == {"role": "assistant", "content": IMAGE}


def test_the_compactor_still_drops_an_empty_unanswered_call():
    msgs = [{"role": "user", "content": "hi"},
            {"role": "assistant", "content": [], "tool_calls": [_call("a")]},
            {"role": "assistant", "content": "  ", "tool_calls": [_call("b")]}]
    assert _sanitize_tool_messages(msgs) == [{"role": "user", "content": "hi"}]


def test_words_and_their_calls_go_back_as_one_turn():
    msgs = [
        {"role": "user", "content": "list files"},
        {"role": "assistant", "content": "Let me look."},
        {"role": "assistant", "content": None, "tool_calls": [_call("a")]},
        {"role": "tool", "tool_call_id": "a", "content": "x.txt"},
    ]
    out = _sanitize_llm_messages(msgs)
    assert [m["role"] for m in out] == ["user", "assistant", "tool"]
    assert out[1]["content"] == "Let me look."
    assert out[1]["tool_calls"][0]["id"] == "a"


def test_reasoning_or_the_boundary_keeps_two_turns():
    for first in ({"role": "assistant", "content": "thinking out loud",
                   "reasoning_content": "r"},
                  {"role": "assistant", "content": _REFERENCE_CONTEXT_BOUNDARY}):
        msgs = [{"role": "user", "content": "go"}, first,
                {"role": "assistant", "content": None, "tool_calls": [_call("a")]},
                {"role": "tool", "tool_call_id": "a", "content": "ok"}]
        out = _sanitize_llm_messages(msgs)
        assert [m["role"] for m in out] == ["user", "assistant", "assistant", "tool"]


def test_the_repair_is_a_fixed_point():
    msgs = [
        {"role": "tool", "tool_call_id": "z", "content": "orphan"},
        {"role": "user", "content": "a"},
        {"role": "assistant", "content": "first"},
        {"role": "assistant", "content": None, "tool_calls": [_call("a"), _call("b")]},
        {"role": "tool", "tool_call_id": "a", "content": "1"},
        {"role": "tool", "tool_call_id": "q", "content": "stray"},
        {"role": "assistant", "content": IMAGE, "tool_calls": [_call("c")]},
        {"role": "user", "content": "b"},
        {"role": "user", "content": "c"},
    ]
    once = _sanitize_llm_messages(copy.deepcopy(msgs))
    assert _sanitize_llm_messages(copy.deepcopy(once)) == once
    roles = [m["role"] for m in once]
    assert roles[0] == "user" and "tool" in roles
    for i, m in enumerate(once):
        if m["role"] == "tool":
            parent = next(p for p in reversed(once[:i]) if p["role"] != "tool")
            assert m["tool_call_id"] in {c["id"] for c in parent["tool_calls"]}
