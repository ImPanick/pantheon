# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2488` — the rules for a comment on a document, kept apart from the
routes so they are tested without a server.

A comment is a remark (`body`) on some words (`quote`). The editor sends the
words it was made on, a few words before them (`prefix`) and where they
started (`position`, counted the way the browser counts, in UTF-16 units);
`static/js/mdComments.js` uses those three to find the words again after the
document changes. Nothing here reads the document: the anchor is the
editor's to place and to find.
"""
from typing import Any, Dict, Optional

#: A comment is a note, not a second document.
MAX_BODY = 4000
#: The words a comment is on. A long selection keeps its start, which is
#: enough to find it again and to show which part it was.
MAX_QUOTE = 2000
#: The words before the selection that tell two copies of it apart.
MAX_PREFIX = 64


class CommentError(ValueError):
    """A comment the editor cannot keep, said in words the writer can act on."""


def clean_body(body: Any) -> str:
    text = str(body if body is not None else "").strip()
    if not text:
        raise CommentError("Write the comment first.")
    if len(text) > MAX_BODY:
        raise CommentError(f"That comment is too long. Keep it under {MAX_BODY:,} characters.")
    return text


def clean_anchor(quote: Any, prefix: Any, position: Any) -> Dict[str, Any]:
    """The words a comment is on, checked. A comment needs words to point at."""
    q = str(quote if quote is not None else "")
    if not q.strip():
        raise CommentError("Select the words to comment on first.")
    try:
        pos = int(position if position is not None else 0)
    except (TypeError, ValueError) as exc:
        raise CommentError("The comment's position is not a number.") from exc
    p = str(prefix if prefix is not None else "")
    return {
        "quote": q[:MAX_QUOTE],
        "prefix": p[-MAX_PREFIX:] if p else "",
        "position": max(0, pos),
    }


def summary(c: Any) -> Dict[str, Any]:
    """What the editor gets for one comment."""
    return {
        "id": c.id,
        "document_id": c.document_id,
        "quote": c.quote or "",
        "prefix": c.prefix or "",
        "position": c.position or 0,
        "body": c.body or "",
        "resolved": bool(c.resolved),
        "created_at": c.created_at.isoformat() if getattr(c, "created_at", None) else None,
        "updated_at": c.updated_at.isoformat() if getattr(c, "updated_at", None) else None,
    }


def ordered(rows: list, *, include_resolved: Optional[bool] = True) -> list:
    """Open comments first, each group in the order the words come in the
    document; resolved ones only when asked for."""
    keep = [r for r in rows if include_resolved or not r.resolved]
    return sorted(keep, key=lambda r: (bool(r.resolved), r.position or 0))
