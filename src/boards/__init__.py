# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pantheon Boards (`B2450`): the Kanban that people, Apollo and agents work from.

A board is part of Apollo. Apollo sees every board its person can see, sorts
what comes in and hands a card to a lead; the card is then bound to an Apollo
goal and moves as the goal does, so a board needs no runtime of its own
(`/mnt/project-files/pantheon/kanban/plan.md`, the choice it was built on).

  * `service` — boards, columns, cards, comments, links and the event feed,
    with every rule a model could be talked out of enforced here, not in a
    prompt: agent-filed cards land in the Inbox, an agent moves only the
    cards handed to it and never past Review, Done needs a person, and WIP
    limits hold on every move;
  * `goals`   — handing a card to an Apollo goal, and the goal moving the card;
  * `tool`    — the `board` tool every model reaches it through, native or fenced.
"""

from src.boards.errors import BoardRefused  # noqa: F401
