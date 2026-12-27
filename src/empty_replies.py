# SPDX-License-Identifier: AGPL-3.0-or-later
"""What Pantheon says where a reply would stand when the model gave none.

Written by the agent loop and read back by Apollo, which must not take one of
these for a lead's report: a goal once read Done with such a sentence as its
outcome. One list, so a new sentence is known on both sides (`B2940`, `B2941`).
"""
from __future__ import annotations

import re
from typing import Optional, Tuple

EMPTY = ("The model returned an empty response. Please try again or switch to a "
         "different model.")
#: By the reason the provider gave for stopping.
BY_REASON = {
    "content_filter": "The model declined to answer this. Try wording it differently, "
                      "or switch to a different model.",
    "length": "The model used its whole reply length on reasoning and never reached an answer. "
              "Raise the reply length in the preset, lower the reasoning effort, or switch to a "
              "different model.",
}
_NO_CALL = "The model kept {what}, so nothing ran and it gave no answer."
_NO_CALL_RE = re.compile(
    r"The model kept ((?:asking for a tool|making a tool call) that .*?), so nothing ran and it gave no answer\.", re.S)


def no_usable_call(what: str) -> str:
    """The turn's last word where every call named no tool or couldn't be read."""
    return _NO_CALL.format(what=what)


def without_notices(text: str) -> Tuple[str, Optional[str]]:
    """`text` with these sentences taken out, and what the last one said the
    model did, or None when it says no more than that the reply was empty."""
    why = None
    text = text.replace(EMPTY, "")
    for notice in BY_REASON.values():
        if notice in text:
            text = text.replace(notice, "")
            why = notice.split(". ")[0].removeprefix("The model ")
    for call in _NO_CALL_RE.finditer(text):
        why = "kept " + call.group(1)
    return _NO_CALL_RE.sub("", text), why
