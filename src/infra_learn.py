# SPDX-License-Identifier: AGPL-3.0-or-later
"""After a turn: what the person said about their machines goes on their map.
`B2722`.

The owner, 2026-12-24: *"As Apollo talks to the user, it can also add
endpoints like this based on conversation (like memory)"*.

In a turn with tools Apollo adds what it hears itself (`infra`, told by
`infra_words.turn_messages`). A chat with no tools, or a small model that let it
pass, is what this is for: when the person's message gives an address that is
still not on their map, one side call reads *their messages only* (never a
page, a file or a reply, so none of those can put anything here) and says what
to add, and `infra_words.put` holds each to their words. What it adds they
hear about in their inbox, and can undo.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Optional

from src import infra as I
from src import infra_words as W

logger = logging.getLogger(__name__)

READ_BACK = 6
MOST_AT_ONCE = 20
_SYSTEM = (
    "You read what a person wrote in a chat and list the machines and services of their own that they "
    "describe with an address. Answer with a JSON array and nothing else. Each item: "
    '{"name": what they call it, "address": its IP or host name as written, "port": number or null, '
    '"inside": the name of the machine it runs in, or null}. List a machine before what runs in it. '
    "Leave out an address they only ask about, one that is an example or someone else's, and anything "
    "with no name. Answer [] when there is none."
)


async def learn(session_id: Optional[str], owner: Optional[str], url: str, model: str,
                headers: Optional[dict] = None) -> List[Dict[str, Any]]:
    """Add what the newest messages describe; the changes made."""
    from services.memory.memory_extractor import EXTRACT_MAX_TOKENS, _parse_extraction_json
    from src.llm_core import llm_call_async
    said = (await asyncio.to_thread(W.person_words, session_id, owner))[-READ_BACK:]
    if not said or not await asyncio.to_thread(W.new_addresses, owner, said[-1]):
        return []
    have = ", ".join(n["name"] for n in await asyncio.to_thread(I.names, owner))
    raw = await llm_call_async(
        url, model,
        [{"role": "system", "content": _SYSTEM},
         {"role": "user", "content": (f"Already listed: {have}\n\n" if have else "")
          + "What they wrote:\n\n" + "\n\n".join(m[:4000] for m in said) + "\n\nThe JSON array:"}],
        temperature=0.0, max_tokens=EXTRACT_MAX_TOKENS, max_tokens_floor=EXTRACT_MAX_TOKENS, headers=headers)
    made: List[Dict[str, Any]] = []
    for item in _parse_extraction_json(raw)[:MOST_AT_ONCE]:
        if not isinstance(item, dict) or not item.get("name") or not item.get("address"):
            continue
        data = {k: item[k] for k in ("name", "address", "port", "inside") if item.get(k) not in (None, "")}
        try:
            got = await asyncio.to_thread(W.put, owner, session_id, "add", data, suggest=False)
        except I.InfraRefused as e:
            logger.debug("infra learn: left one out: %s", e.sentence)
            continue
        if got["state"] == "applied":
            made.append({"name": " ".join(str(data["name"]).split()), "change": got["change"]})
    if made:
        await asyncio.to_thread(_tell, owner, [m["name"] for m in made], session_id)
    return made


def _tell(owner: Optional[str], names: List[str], session_id: Optional[str] = None) -> None:
    from src import notifications
    from src.owner_ids import account_id_of
    who = account_id_of(owner)
    if who:
        shown = ", ".join(f"“{n}”" for n in names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")
        notifications.file([who], kind="infra", actor_id=None, title=f"On your infrastructure map: {shown}",
                           body="From what you said in a chat. Change or undo it in Settings.",
                           link="#/infrastructure", subject=f"chat:{session_id}" if session_id else "")


__all__ = ["learn"]
