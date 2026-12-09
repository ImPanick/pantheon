# SPDX-License-Identifier: AGPL-3.0-or-later
"""The one refusal a board raises: a sentence a person can read, and a status."""

from src.apollo.errors import ApolloRefused


class BoardRefused(ApolloRefused):
    """A board is Apollo's, so its refusals are Apollo's: a route that catches
    one catches the other, and a model reads the same kind of sentence."""
