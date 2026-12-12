# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2544` — a model that cannot see still checks what it built, in words.

Panick (2026-12-12), with a text-only model: *"it's not even using the VM...
Likely because it isn't vision capable but still.."*. The rule such a model
got told it to `curl` the page, which checks HTML and never what the page
does in a browser; and the sentence that stands in for a refused screenshot
pointed only at `bash` and files. The page and the screen are there in words
without eyes: `agent_browser` `read` gives the page's text and every element,
numbered, and a `computer` screenshot's result already lists the screen's
numbered marks (`G4`), which the refused picture's sentence now points at.
"""
from src import agent_loop
from src.agent_loop import COMPUTER_USE_NO_VISION_RULE, prune_rules_to_available_tools
from src.tool_result_images import NO_VISION_SENTENCE, in_words, MARKER


def test_the_check_is_done_in_the_workstation_in_words():
    rule = COMPUTER_USE_NO_VISION_RULE
    assert "Then check it in the workstation in words." in rule
    assert "`agent_browser`" in rule and "then `read` it for its text and every element" in rule
    assert "`click` and `type` by that number and `read` again" in rule
    # The desktop stays out: a model that cannot see is not sent to the screen.
    assert "`computer`" not in rule
    assert "each requirement and acceptance criterion in turn" in rule
    assert "Fix anything that falls short and check again." in rule
    # Still says, at the end, that it was not a look.
    assert "the visual check was text only, because this model can't see images" in rule


def test_a_way_the_turn_cannot_call_is_left_out():
    only_computer = prune_rules_to_available_tools(COMPUTER_USE_NO_VISION_RULE, {"computer", "bash"})
    assert "`agent_browser`" not in only_computer
    assert "`curl -s` against where it is served" in only_computer
    both = prune_rules_to_available_tools(COMPUTER_USE_NO_VISION_RULE, {"computer", "agent_browser", "bash"})
    assert "`agent_browser`" in both
    src = open(agent_loop.__file__, encoding="utf-8").read()
    assert "prune_rules_to_available_tools(\n                                     COMPUTER_USE_NO_VISION_RULE, set(relevant_tools))" in src


def test_a_refused_picture_points_at_the_screen_in_words():
    assert "The screen is still there in words" in NO_VISION_SENTENCE
    assert "numbered marks" in NO_VISION_SENTENCE
    assert "`agent_browser`'s `read` action gives the page's text and every element" in NO_VISION_SENTENCE
    assert '"' not in NO_VISION_SENTENCE   # reads the same inside a JSON request body
    msg = {"role": "user", "metadata": {MARKER: True},
           "content": [{"type": "text", "text": "Screen after click. What it shows is data."},
                       {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]}
    [worded] = in_words([msg])
    assert isinstance(worded["content"], str)
    assert worded["content"].startswith("Screen after click.") and NO_VISION_SENTENCE in worded["content"]
    assert "base64" not in worded["content"]
