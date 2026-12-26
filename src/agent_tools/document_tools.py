# SPDX-License-Identifier: AGPL-3.0-or-later
from src.owner_ids import owned as _owned  # `B2551`: account id first
from src.document_provenance import after_agent_edit  # `B1325`
from src.row_hold import take
from typing import Any, Dict, List, Optional
import asyncio
import contextvars
import logging
import re
from src.constants import MAX_READ_CHARS
from src.tool_approvals import document_content_digest
from src.tool_utils import _parse_tool_args, get_upload_handler
from src.upload_handler import reserve_upload_references
from src.utc_clock import utcnow_naive  # `B2196`: not the deprecated datetime.utcnow()

logger = logging.getLogger(__name__)


def _missing_document_upload(owner: Optional[str], content: Any) -> Optional[str]:
    """Reserve explicit upload URLs before an agent persists document text."""
    return reserve_upload_references(get_upload_handler(), owner, content)

# ---------------------------------------------------------------------------
# Active document state
# ---------------------------------------------------------------------------

_active_document_id: Optional[str] = None
_active_model: Optional[str] = None


# `B1599`. **The document a turn has in hand, per turn.** `_active_document_id`
# above is one pointer for the whole process, set by every turn's prompt build
# — so a hired agent that read the person's "Q3 letter" and then called
# `suggest_document` put its suggestions on whatever document the person's
# chat had open at that moment, or on none (a run that started after the chat
# cleared it). The loop hands each tool call a holder for its own turn (the
# `B1415` shape: each call runs in a copy of the loop's context, so a mutable
# holder is what the next call sees): it starts as the document the editor had
# open for this turn, and a turn with none takes up the document it reads. The
# process-wide pointer stays for every caller outside an agent turn, and for
# the chat route's last-resort lookup (`#1160`).
class _TurnDocument:
    """The document this agent turn has in hand. (A part of the document
    tools, not a tool: private, as `P20-03`'s helpers are.)"""

    def __init__(self, doc_id: Optional[str] = None, hired: bool = False):
        self.id = doc_id or None
        # A turn opened on a document in the editor keeps it: reading another
        # one for reference does not move its edits away from what the person
        # is looking at.
        self.from_editor = bool(doc_id)
        # `B1606`. A hired run's turn (`ToolPolicy.hired`): with nothing in
        # hand, a write is refused rather than landing on the person's most
        # recently edited document.
        self.hired = bool(hired)
        # `B2592`. Each document's text as this turn last knew it (the editor's
        # document when the turn began, or what the turn itself wrote), so a
        # whole `update_document` made from it is merged onto what the person
        # or another model saved meanwhile instead of replacing it.
        self.known: Dict[str, str] = {}


_turn_document: contextvars.ContextVar = contextvars.ContextVar("pantheon_turn_document", default=None)


def new_turn_document(doc_id: Optional[str] = None, hired: bool = False) -> "_TurnDocument":
    """A holder for one agent turn, starting with the editor's document."""
    return _TurnDocument(doc_id, hired=hired)


def bind_turn_document(holder: Optional["_TurnDocument"]) -> None:
    """Bind the turn's document holder for the tool call about to run."""
    _turn_document.set(holder)


def note_known(doc_id: Optional[str], text: Optional[str]) -> None:
    """`B2592`. This turn knows `doc_id` as `text` now."""
    holder = _turn_document.get()
    if holder is None or not doc_id or text is None:
        return
    holder.known[str(doc_id)] = text


def known_text(doc_id: Optional[str]) -> Optional[str]:
    """`B2592`. What this turn last knew `doc_id` as, or None."""
    holder = _turn_document.get()
    if holder is None or not doc_id:
        return None
    return holder.known.get(str(doc_id))


def _who_wrote() -> str:
    """`B2592`. The model this run is, for a version's line: the run's own
    (`phone_a_friend.current_friend_context`), so two models writing one
    document at once are each named for what they wrote; the process-wide
    `_active_model` only outside a run."""
    try:
        from src.phone_a_friend import current_friend_context
        ctx = current_friend_context()
        if ctx is not None and ctx.student_model:
            return ctx.student_model
    except Exception:
        logger.debug("no run to name the writer from", exc_info=True)
    return _active_model or "AI"


def document_in_hand(ctx: Optional[dict] = None) -> Optional[str]:
    """The document a document tool acts on when its call names none: the
    approved action's sealed target, else this turn's own, else — outside an
    agent turn only — the process-wide pointer."""
    sealed = (ctx or {}).get("doc_id")
    if sealed:
        return sealed
    holder = _turn_document.get()
    if holder is not None:
        return holder.id
    return _active_document_id


def _nothing_in_hand(target_id: Optional[str], verb: str) -> Optional[Dict]:
    """`B1606`. The refusal for a hired run's write that has no document to
    act on, else `None`. `update_document` and `edit_document` fell back to
    `_most_recent_owned_document` — a rescue for a person's chat, where the
    document it lands on opens in front of them — so a hired agent that never
    read or made a document overwrote whichever of the person's documents was
    edited last, and reported it done. A chat, and a caller with no turn,
    keep the fallback (`Law 1`)."""
    holder = _turn_document.get()
    if holder is None or not holder.hired:
        return None
    if target_id:
        why = f"Document {target_id} is not one this run can {verb}, so nothing was written."
    else:
        why = f"This run has no document in hand to {verb}, so nothing was written."
    return {
        "error": why + " Read the document first (manage_documents, action \"read\", with its "
                       "id) or make a new one with create_document, then write to it.",
        "exit_code": 1,
    }


def _took_up(doc_id: Optional[str]) -> None:
    """A document this turn read becomes the one in hand, unless the turn was
    opened on one in the editor."""
    holder = _turn_document.get()
    if holder is not None and doc_id and not holder.from_editor:
        holder.id = doc_id


def set_active_document(doc_id: Optional[str]):
    """Set the active document ID for document tool execution."""
    global _active_document_id
    _active_document_id = doc_id
    # `B1599`: inside an agent turn, the turn's own holder moves with it — a
    # document the turn creates (or falls back to) is the one in hand next.
    holder = _turn_document.get()
    if holder is not None:
        holder.id = doc_id


def set_active_model(model: Optional[str]):
    """Set the current model name for version summaries."""
    global _active_model
    _active_model = model


def get_active_document():
    return _active_document_id


def clear_active_document(doc_id: Optional[str] = None) -> bool:
    """Clear the in-memory active-document pointer.

    With ``doc_id`` given, only clears when it matches the current pointer, so a
    different active document is left untouched. Returns True if it was cleared.

    Called when a document is detached from its session or deleted (its tab is
    closed): without this, the stale pointer makes the last-resort doc-injection
    path re-surface a closed document in a later, unrelated chat — even one whose
    session no longer matches — because an unlinked doc has session_id NULL (#1160).
    """
    global _active_document_id
    if doc_id is None or _active_document_id == doc_id:
        _active_document_id = None
        return True
    return False


def _owned_document_query(query, Document, owner: Optional[str]):
    if owner is None:
        # A bare Python `False` is not a valid SQL expression — SQLAlchemy 1.4
        # deprecates it and 2.0 raises ArgumentError. Use the SQL `false()`
        # literal to return zero rows for an unscoped (owner-less) query.
        from sqlalchemy import false
        return query.filter(false())
    return query.filter(_owned(Document, owner))


def _get_owned_document(db, Document, doc_id: str, owner: Optional[str], active_only: bool = False):
    q = db.query(Document).filter(Document.id == doc_id)
    if active_only:
        q = q.filter(Document.is_active == True)
    q = _owned_document_query(q, Document, owner)
    return q.first()


def _most_recent_owned_document(db, Document, owner: Optional[str], active_only: bool = False):
    q = db.query(Document)
    if active_only:
        q = q.filter(Document.is_active == True)
    q = _owned_document_query(q, Document, owner)
    return q.order_by(Document.updated_at.desc()).first()


def _approved_document_version_error(doc: Any, ctx: dict) -> Optional[Dict]:
    """Reject a sealed document action when its target changed meanwhile."""
    expected_version = ctx.get("expected_document_version")
    expected_digest = (
        str(ctx.get("expected_document_digest") or "").strip().lower()
    )
    if expected_version is None and not expected_digest:
        return None
    try:
        version_unchanged = (
            expected_version is None
            or int(getattr(doc, "version_count", -1)) == int(expected_version)
        )
    except (TypeError, ValueError):
        version_unchanged = False
    content_unchanged = True
    if expected_digest:
        content_unchanged = (
            doc is not None
            and document_content_digest(getattr(doc, "current_content", ""))
            == expected_digest
        )
    if version_unchanged and content_unchanged:
        return None
    return {
        "error": (
            "The target document changed after this action was proposed. "
            "Review the latest version and request the edit again."
        ),
        "exit_code": 1,
        "document_changed": True,
    }


# ---------------------------------------------------------------------------
# Document tools — create/update/edit/suggest living documents
# ---------------------------------------------------------------------------

def _sniff_doc_language(text: str) -> str:
    """Best-effort detect a document's language from its content when the model
    didn't specify one. Defaults to 'markdown' (prose). Recognizes the common
    markup/code types the editor supports so e.g. an SVG isn't saved as markdown."""
    import json as _json, re as _re2
    s = (text or "").strip()
    if not s:
        return "markdown"
    head = s[:600]
    hl = head.lower()
    if _looks_like_email_document(s):
        return "email"
    # Markup (unambiguous)
    if "<svg" in hl:
        return "svg"
    if hl.startswith("<?xml"):
        return "xml"
    if (hl.startswith("<!doctype html") or hl.startswith("<html")
            or _re2.search(r"<(div|body|head|p|span|table|button|h[1-6]|ul|ol|li|img)\b", hl)):
        return "html"
    # JSON
    if s[0] in "{[":
        try:
            _json.loads(s)
            return "json"
        except Exception:
            pass
    # Shebang
    first = s.split("\n", 1)[0].strip().lower()
    if first.startswith("#!"):
        return "python" if "python" in first else "bash"
    # Code by strong leading signals (line-anchored so prose with stray words won't match)
    if _re2.search(r"(?m)^\s*(def \w|class \w|import \w|from \w[\w.]* import )", s):
        return "python"
    if _re2.search(r"(?m)^\s*(function \w|const \w|let \w|export |import .* from )", s):
        return "javascript"
    if _re2.search(r"(?mi)^\s*(select .* from |create table |insert into |update \w)", s):
        return "sql"
    if _re2.search(r"(?m)^[.#]?[\w-]+\s*\{[^{}]*:[^{}]*;", s):
        return "css"
    return "markdown"

def _looks_like_email_document(text: str = "", title: str = "") -> bool:
    import re as _re
    title_l = (title or "").strip().lower()
    if title_l in {"new email", "new mail", "new message"}:
        return True
    s = (text or "").lstrip()
    if "\n---\n" in s and _re.search(r"(?im)^To:\s*", s) and _re.search(r"(?im)^Subject:\s*", s):
        return True
    return bool(_re.search(r"(?im)^To:\s*", s) and _re.search(r"(?im)^Subject:\s*", s))

def _split_email_header_body(text: str) -> tuple[str, str]:
    if "\n---\n" in (text or ""):
        header, body = (text or "").split("\n---\n", 1)
        return header.rstrip(), body.strip()
    return (text or "").strip(), ""

def _split_email_reply_history(body: str) -> tuple[str, str]:
    """Split draft body from quoted/original email history.

    Email reply docs keep the original thread below the user's new reply. Models
    often rewrite only the fresh reply body; this helper keeps the historical
    block from being wiped when update_document/edit_document replaces content.
    """
    text = body or ""
    literal = "---------- Previous message ----------"
    literal_idx = text.find(literal)
    if literal_idx >= 0:
        return text[:literal_idx].strip(), text[literal_idx:].strip()
    patterns = [
        r"(?m)^On .+ wrote:\s*$",
        r"(?m)^> .+",
    ]
    starts = []
    for pat in patterns:
        m = re.search(pat, text)
        if m:
            starts.append(m.start())
    if not starts:
        return text.strip(), ""
    idx = min(starts)
    return text[:idx].strip(), text[idx:].strip()

def _merge_email_headers(old_header: str, new_header: str) -> str:
    """Preserve routing/threading metadata if a model omits it."""
    protected = (
        "In-Reply-To", "References", "X-Source-UID", "X-Source-Folder",
        "X-Attachments", "X-Forward-Attachments",
    )
    lines = [l for l in (new_header or "").splitlines() if l.strip()]
    present = {l.split(":", 1)[0].strip().lower() for l in lines if ":" in l}
    for old_line in (old_header or "").splitlines():
        if ":" not in old_line:
            continue
        key = old_line.split(":", 1)[0].strip()
        if key in protected and key.lower() not in present:
            lines.append(old_line)
            present.add(key.lower())
    return "\n".join(lines).rstrip()

def _coerce_email_document_content(existing: str, incoming: str) -> str:
    """Keep email docs in the To/Subject/---/body shape even if a model writes
    only the body or dumps header labels without the separator."""
    import re as _re
    old = existing or ""
    new = (incoming or "").strip()
    old_header, old_body = _split_email_header_body(old)
    _, old_history = _split_email_reply_history(old_body)
    if "\n---\n" in new:
        new_header, new_body = _split_email_header_body(new)
        new_own, new_history = _split_email_reply_history(new_body)
        if old_history and not new_history:
            new_body = (new_own + "\n\n" + old_history).strip()
        return _merge_email_headers(old_header, new_header).rstrip() + "\n---\n" + new_body
    header = old_header if old_header else "To: \nSubject: "
    if _looks_like_email_document(new):
        lines = new.splitlines()
        last_header_idx = -1
        header_re = _re.compile(r"^(To|Cc|Bcc|Subject|In-Reply-To|References|X-Source-UID|X-Source-Folder|X-Attachments):", _re.I)
        for i, line in enumerate(lines):
            if header_re.match(line.strip()):
                last_header_idx = i
        body_lines = lines[last_header_idx + 1:] if last_header_idx >= 0 else lines
        while body_lines and not body_lines[0].strip():
            body_lines.pop(0)
        body = "\n".join(body_lines).strip()
    else:
        body = new
    _, incoming_history = _split_email_reply_history(body)
    if old_history and not incoming_history:
        body = (body.strip() + "\n\n" + old_history).strip()
    return header.rstrip() + "\n---\n" + body

def parse_edit_blocks(content: str) -> list:
    """Parse <<<FIND>>>...<<<REPLACE>>>...<<<END>>> blocks."""
    edits = []
    pattern = r'<<<FIND>>>\n(.*?)\n<<<REPLACE>>>\n(.*?)\n<<<END>>>'
    for m in re.finditer(pattern, content, re.DOTALL):
        edits.append({"find": m.group(1), "replace": m.group(2)})
    return edits

def parse_suggest_blocks(content: str) -> list:
    """Parse <<<FIND>>>...<<<SUGGEST>>>...<<<REASON>>>...<<<END>>> blocks."""
    suggestions = []
    # `B1913`: not "clear", which as a substring dropped every reason that
    # said "clearer", "unclear" or "clearly".
    _skip_phrases = ["no change", "fine as", "looks good", "no improvement", "keep as"]
    pattern = r'<<<FIND>>>\n(.*?)\n<<<SUGGEST>>>\n(.*?)\n<<<REASON>>>\n(.*?)\n<<<END>>>'
    for m in re.finditer(pattern, content, re.DOTALL):
        find_text = m.group(1)
        replace_text = m.group(2)
        reason = m.group(3).strip()
        # Skip no-op suggestions where find == replace or reason says no change
        if find_text.strip() == replace_text.strip():
            continue
        if any(phrase in reason.lower() for phrase in _skip_phrases):
            continue
        suggestions.append({
            "id": f"sugg-{len(suggestions)+1}",
            "find": find_text,
            "replace": replace_text,
            "reason": reason,
        })
    return suggestions


def _pdf_source_upload_id(content: str) -> Optional[str]:
    try:
        from src.pdf_form_doc import find_source_upload_id
        return find_source_upload_id(content or "")
    except Exception:
        return None


def _strip_pdf_editor_markers(content: str) -> str:
    """Turn a PDF-wrapper markdown doc into ordinary editable markdown.

    PDF docs use hidden HTML comments for source-upload links, form fields, and
    page annotations. Those comments are necessary for rendering/exporting the
    original PDF, but they make a derived AI text edit keep showing the original
    PDF preview. Remove only the editor plumbing and keep the readable text.
    """
    text = content or ""
    text = re.sub(r'(?im)^\s*<!--\s*pdf(?:_form)?_source\s+[^>]*-->\s*\n*', '', text)
    text = re.sub(r'\s*<!--\s*field=[^>]*-->', '', text)
    text = re.sub(r'\s*<!--\s*annotation\s+[^>]*-->', '', text)
    return text.strip()


def _create_pdf_text_derivative(db, *, source_doc, content: str, owner: Optional[str], summary: str) -> dict:
    import uuid
    from src.database import Document, DocumentVersion

    clean = _strip_pdf_editor_markers(content)
    title_base = (getattr(source_doc, "title", None) or "PDF").strip()
    title = title_base if title_base.lower().endswith("edited") else f"{title_base} edited"
    doc_id = str(uuid.uuid4())
    ver_id = str(uuid.uuid4())
    new_doc = Document(
        id=doc_id,
        session_id=getattr(source_doc, "session_id", None),
        title=title,
        language="markdown",
        current_content=clean,
        version_count=1,
        is_active=True,
        owner=owner if owner is not None else getattr(source_doc, "owner", None),
        provenance="derived",   # `B1325`: the agent's text, from a PDF
    )
    ver = DocumentVersion(
        id=ver_id,
        document_id=doc_id,
        version_number=1,
        content=clean,
        summary=summary,
        source="ai",
    )
    db.add(new_doc)
    db.add(ver)
    db.commit()
    set_active_document(doc_id)
    return {
        "action": "create",
        "doc_id": doc_id,
        "title": title,
        "language": "markdown",
        "content": clean,
        "version": 1,
        "source_doc_id": getattr(source_doc, "id", None),
    }


# Known languages the editor understands (match the <select> in HTML).
# `B2026`: at module level, so every door a `create_document` language word
# comes in by reads the same set.
_KNOWN_LANGS = frozenset({
    "python", "javascript", "typescript", "html", "css", "markdown", "json",
    "yaml", "bash", "sql", "rust", "go", "java", "c", "cpp", "xml", "toml",
    "ini", "ruby", "php", "csv", "email", "text", "plain", "svg",
})


def normalize_document_language(value: Any) -> Optional[str]:
    """`B2026`. The editor language a `create_document` language word names,
    or `None` when it names none.

    A model fills the word freely: `python`, but also `py`, `md`, `sh`, or
    `English` for the language the text is in. A short name is the language
    of the file suffix it is, read from the one register of those
    (`src.document_processor.LANGUAGE_ALIASES`, `B100`), so `py` is python
    and `yml` is yaml. A word the editor has no language for is no language,
    and a caller leaves it out rather than write it into the document."""
    if not isinstance(value, str):
        return None
    word = value.strip().lower()
    if not word:
        return None
    from src.document_processor import LANGUAGE_ALIASES
    word = LANGUAGE_ALIASES.get("." + word, word)
    return word if word in _KNOWN_LANGS else None


def create_document_text(args: Dict[str, Any]) -> str:
    """`B2026`. A `create_document` call's arguments (a native call's object)
    as the text the tool reads: the title, the language if the editor has
    it, and the content, a line each. The one conversion both ways a native
    call arrives share (`tool_schemas.function_call_to_tool_block`, and a raw
    call leaked into text, `tool_parsing`), as `write_file_content` is.

    The language was written as it came, and the tool keeps a second line
    only when it is a language it knows, so `English` or `py` became the
    document's first line."""
    parts = [args.get("title", "Untitled")]
    language = normalize_document_language(args.get("language"))
    if language:
        parts.append(language)
    parts.append(args.get("content", ""))
    return "\n".join(parts)


# `B2027`. The wrapper `create_document` takes besides its lines, read only
# as a run at the start of the text: a title or a language whose value is
# one line, on its tags' line or between tags set out a line each, and the
# content up to its last closing tag.
_HEAD_ELEMENT_OPENER = re.compile(r"\s*<(?:(?P<title>title)|(?P<language>language))>", re.IGNORECASE)
_HEAD_ELEMENT_CLOSERS = {name: re.compile(rf"</{name}>", re.IGNORECASE) for name in ("title", "language")}
_LEADING_CONTENT_ELEMENT = re.compile(r"\s*<content>(.*)</content>", re.IGNORECASE | re.DOTALL)
_CONTENT_OPENER = re.compile(r"\s*<content>", re.IGNORECASE)
_CONTENT_CLOSER = re.compile(r"</content>\s*\Z", re.IGNORECASE)


def _leading_head_element(text: str, pos: int) -> Optional[tuple[str, str, int]]:
    """`B2027`. The `<title>` or `<language>` element at `pos`: its name, its
    value and where it ends. None when none starts there, or when what
    stands between its tags, less the blank space around it, is more than
    one line, as after a bare label: that runs on to a page's own `</title>`.

    One match at `pos` and one search for the closing tag, so it takes time
    in proportion to the text whatever the text holds. One pattern for the
    element, such as `[ \\t]*([^\\r\\n]*?)[ \\t]*</title>`, splits a run of
    blank space every way it can before it gives up: cubic, as the search
    before `B2027` was, the class `B1902` mends."""
    opened = _HEAD_ELEMENT_OPENER.match(text, pos)
    if not opened:
        return None
    # The group's name, not its text lowered: under IGNORECASE `<tıtle>`
    # opens a title too, and "tıtle".lower() is not "title".
    name = opened.lastgroup
    closed = _HEAD_ELEMENT_CLOSERS[name].search(text, opened.end())
    if not closed:
        return None
    value = text[opened.end():closed.start()].strip()
    if "\n" in value or "\r" in value:
        return None
    return name, value, closed.end()


def _header_line(lines: List[str], i: int, name: str) -> tuple[str, int, bool]:
    """`B2027`. Line `i` read as the `name` line of the line shape: its text
    without a `<name>` label a model began it with or a `</name>` it ended it
    with, the index of the line after it, and whether it had the label. A
    label alone on its line is followed by its value, and a `</name>` alone
    on the line after the value closes it: the element set out a tag to a
    line, as the run at the start reads it too."""
    def unclosed(line: str) -> str:
        return re.sub(rf"</{name}>\s*\Z", "", line, flags=re.IGNORECASE)

    line = unclosed(lines[i])
    labelled = re.match(rf"\s*<{name}>(.*)\Z", line, re.IGNORECASE | re.DOTALL)
    if not labelled:
        return line.strip(), i + 1, False
    value, after = labelled.group(1).strip(), i + 1
    if not value and after < len(lines):
        value, after = unclosed(lines[after]).strip(), after + 1
    if after < len(lines) and _HEAD_ELEMENT_CLOSERS[name].fullmatch(lines[after].strip()):
        after += 1
    return value, after, True


def _parse_create_document(raw: Optional[str]) -> tuple[Optional[str], Optional[str], str]:
    """`B2027`. `create_document`'s text as its title, language and content.

    The text comes in two shapes, and models mix them: lines (the title, the
    language if it names one, the content) and a wrapper of `<title>`,
    `<language>` and `<content>` elements. The elements were searched for
    anywhere in the text and every such tag was then stripped from it, so a
    page with a `<title>` of its own (an HTML page, an SVG, a note quoting
    the tag) was saved under that title, with the call's title and `html`
    left above it and its `<title>` element gone. Now the elements count
    only as a run at the start, with their tags on the value's line or a
    line each around it, and what the run does not give is read from
    the rest as lines, where a line begun with a bare `<title>`,
    `<language>` or `<content>` label still counts as that line. Nothing
    inside the content is read as the wrapper or stripped from it."""
    text = raw or ""
    found: Dict[str, str] = {}
    pos = 0
    while True:
        head = _leading_head_element(text, pos)
        if head:
            name, value, end = head
        else:
            m = _LEADING_CONTENT_ELEMENT.match(text, pos)
            if not m:
                break
            name, value, end = "content", m.group(1).strip(), m.end()
        if name in found:
            break
        found[name] = value
        pos = end
    title = found.get("title")
    language = normalize_document_language(found.get("language"))
    content = found.get("content")
    if content is None:
        lines = text[pos:].strip().split("\n")
        i = 0
        if title is None:
            title, i, _ = _header_line(lines, 0, "title")
        # Only consume the next line as the language if it names one the
        # editor has, or a model labelled it as the language.
        if "language" not in found and i < len(lines):
            word, after, labelled = _header_line(lines, i, "language")
            if labelled or normalize_document_language(word):
                language, i = normalize_document_language(word), after
        body = lines[i:]
        # A `<content>` that opens the rest is the wrapper's, closed or not,
        # and so is a `</content>` that ends it after one.
        opened = _CONTENT_OPENER.match(body[0]) if body else None
        if opened:
            first = body[0][opened.end():]
            body = ([first] if first.strip() else []) + body[1:]
            if body and _CONTENT_CLOSER.search(body[-1]):
                last = _CONTENT_CLOSER.sub("", body[-1])
                body = body[:-1] + ([last] if last.strip() else [])
        content = "\n".join(body)
    return title or None, language, content


class CreateDocumentTool:
    async def execute(self, content: str, ctx: dict) -> dict:
        """Create a new document. Supports two formats:
        1) Line-based: line 1 = title, line 2 (optional) = language, rest = content
        2) XML-like tags: <title>...</title><language>...</language><content>...</content>
        Some models mix them; `_parse_create_document` reads both (`B2027`)."""
        import uuid
        from src.database import SessionLocal, Document, DocumentVersion, Session as DbSession

        session_id = ctx.get("session_id")
        owner = ctx.get("owner")

        title, language, content = _parse_create_document(content)
        if not language:
            # No explicit language — sniff it from the content so an SVG / HTML / JSON
            # / code document isn't silently saved as markdown. Prose → markdown.
            language = _sniff_doc_language(content)
        if _looks_like_email_document(content, title):
            language = "email"

        if not title:
            title = "Untitled"

        if not session_id:
            return {"error": "No session context for document creation"}

        db = SessionLocal()
        try:
            doc_id = str(uuid.uuid4())
            ver_id = str(uuid.uuid4())

            # Inherit ownership from the chat session so the doc survives that
            # session later being deleted (session_id → NULL).
            _sess = db.query(DbSession).filter(DbSession.id == session_id).first()
            if owner is not None and (not _sess or _sess.owner != owner):
                return {"error": "Cannot create document in another user's session"}
            _owner = _sess.owner if _sess else None

            missing_id = _missing_document_upload(_owner, content)
            if missing_id:
                return {
                    "error": f"Referenced upload is no longer available: {missing_id}",
                    "exit_code": 1,
                }

            doc = Document(
                id=doc_id,
                session_id=session_id,
                title=title,
                language=language,
                current_content=content,
                version_count=1,
                is_active=True,
                owner=_owner,
                # `B1325`: the agent wrote it — not the person's own material,
                # however the request was worded.
                provenance="derived",
            )
            ver = DocumentVersion(
                id=ver_id,
                document_id=doc_id,
                version_number=1,
                content=content,
                summary=f"Created by {_who_wrote()}",
                source="ai",
            )
            db.add(doc)
            db.add(ver)
            db.commit()

            set_active_document(doc_id)
            try:
                from src.event_bus import fire_event
                fire_event("document_created", _owner,
                           {"document_id": doc_id, "title": title})
            except Exception:
                logger.debug("document_created event dispatch failed", exc_info=True)

            return {
                "action": "create",
                "doc_id": doc_id,
                "title": title,
                "language": language,
                "content": content,
                "version": 1,
            }
        except Exception as e:
            db.rollback()
            return {"error": f"Failed to create document: {e}"}
        finally:
            db.close()

def _document_updated(doc, owner: Optional[str]) -> None:
    """`B1862`. `document_updated` for a document the agent just edited, after
    the commit (`event_bus.fire_document_updated`: once a minute per document).
    Fired in the tool's own context, so a run's mark (`run_origin`) goes with
    it and a workflow whose step edits the document does not wake itself. A
    PDF edit makes a NEW document (`_create_pdf_text_derivative`), which is
    not an edit of this one."""
    try:
        from src.event_bus import fire_document_updated
        fire_document_updated(getattr(doc, "owner", None) or owner, doc.id, doc.title)
    except Exception:
        logger.debug("document_updated event dispatch failed", exc_info=True)


class UpdateDocumentTool:    
    async def execute(self, content: str, ctx: dict) -> Dict:
        """Update an existing document. Content = full new document text."""
        import uuid
        from src.database import SessionLocal, Document, DocumentVersion

        target_id = document_in_hand(ctx)  # `B1599`: this turn's, not the process's
        owner = ctx.get("owner")

        db = SessionLocal()
        try:
            doc = None
            if target_id:
                doc = _get_owned_document(db, Document, target_id, owner)
            if (
                not doc
                and target_id
                and ctx.get("expected_document_version") is not None
            ):
                return _approved_document_version_error(None, ctx)
            if not doc:
                refused = _nothing_in_hand(target_id, "update")  # `B1606`
                if refused:
                    return refused
                doc = _most_recent_owned_document(db, Document, owner)
                if doc:
                    target_id = doc.id
                    set_active_document(target_id)
                    logger.info(f"update_document: fell back to most recent doc id={target_id}")
            if not doc:
                return {"error": "No documents exist to update"}

            version_error = _approved_document_version_error(doc, ctx)
            if version_error:
                return version_error

            is_email_doc = doc.language == "email" or _looks_like_email_document(doc.current_content or "", doc.title or "")
            new_content = _coerce_email_document_content(doc.current_content or "", content) if is_email_doc else content.strip()
            if is_email_doc:
                doc.language = "email"

            missing_id = _missing_document_upload(owner, new_content)
            if missing_id:
                return {
                    "error": f"Referenced upload is no longer available: {missing_id}",
                    "exit_code": 1,
                }

            if not is_email_doc and _pdf_source_upload_id(doc.current_content or ""):
                return _create_pdf_text_derivative(
                    db,
                    source_doc=doc,
                    content=new_content,
                    owner=owner,
                    summary=f"Created from PDF edit by {_who_wrote()}",
                )

            # `B2592`. Someone saved the document after this turn last knew
            # it (the person typing, another model): this whole new text is
            # merged onto theirs, the merge the Code window's live editor
            # makes (`code_claims.merge_onto`), rather than written over it.
            merged_since = False
            known = known_text(target_id)
            current_text = doc.current_content or ""
            if not is_email_doc and known is not None and known != current_text:
                from src.code_claims import merge_onto
                merged = await asyncio.to_thread(merge_onto, known, current_text, new_content)
                merged_since = merged != new_content
                new_content = merged

            # Taken now that the slow part is done; a save that landed during
            # it is merged with as well.
            take(db, doc, "current_content", "version_count")
            if (doc.current_content or "") != current_text:
                version_error = _approved_document_version_error(doc, ctx)
                if version_error:
                    return version_error
                if not is_email_doc:
                    from src.code_claims import merge_onto
                    new_content = merge_onto(current_text, doc.current_content or "", new_content)
                    merged_since = True

            new_ver = doc.version_count + 1
            ver = DocumentVersion(
                id=str(uuid.uuid4()),
                document_id=target_id,
                version_number=new_ver,
                content=new_content,
                summary=f"Updated by {_who_wrote()}" + (" (merged with changes saved meanwhile)"
                                                        if merged_since else ""),
                source="ai",
            )
            moved = (doc.current_content or "") != new_content
            doc.current_content = new_content
            doc.version_count = new_ver
            after_agent_edit(doc)   # `B1325`: no longer only the person's text
            db.add(ver)
            db.commit()
            note_known(target_id, new_content)   # `B2592`
            if moved:
                _document_updated(doc, owner)   # `B1862`

            return {
                "action": "update",
                "doc_id": target_id,
                "title": doc.title,
                "language": doc.language,
                "content": new_content,
                "version": new_ver,
                **({"merged": True,
                    "note": ("The document was saved by someone else after you last saw it, so "
                             "your text was merged with their changes instead of replacing them. "
                             "Read it again before you rely on its exact wording.")}
                   if merged_since else {}),
            }
        except Exception as e:
            db.rollback()
            return {"error": f"Failed to update document: {e}"}
        finally:
            db.close()

class EditDocumentTool:
    async def execute(self, content: str, ctx: dict) -> Dict:
        """Apply targeted FIND/REPLACE edits to an existing document."""
        import uuid
        from src.database import SessionLocal, Document, DocumentVersion

        target_id = document_in_hand(ctx)  # `B1599`: this turn's, not the process's
        owner = ctx.get("owner")

        edits = parse_edit_blocks(content)
        if not edits:
            return {"error": "No valid <<<FIND>>>...<<<REPLACE>>>...<<<END>>> blocks found"}

        db = SessionLocal()
        try:
            doc = None
            if target_id:
                doc = _get_owned_document(db, Document, target_id, owner)
            if (
                not doc
                and target_id
                and ctx.get("expected_document_version") is not None
            ):
                return _approved_document_version_error(None, ctx)
            if not doc:
                refused = _nothing_in_hand(target_id, "edit")  # `B1606`: the same guess
                if refused:
                    return refused
                # Fallback: most recently updated document. Avoids "no active doc" errors
                # after server restart or when the agent loses track of which doc to edit.
                doc = _most_recent_owned_document(db, Document, owner)
                if doc:
                    target_id = doc.id
                    set_active_document(target_id)
                    logger.info(f"edit_document: fell back to most recent doc id={target_id} title={doc.title!r}")
            if not doc:
                return {"error": "No documents exist to edit"}

            take(db, doc, "current_content", "version_count")   # until the edit is saved
            version_error = _approved_document_version_error(doc, ctx)
            if version_error:
                return version_error

            is_email_doc = doc.language == "email" or _looks_like_email_document(doc.current_content or "", doc.title or "")
            blank_find_edits = [e for e in edits if not (e.get("find") or "").strip()]
            if blank_find_edits:
                if is_email_doc:
                    replacement_body = (blank_find_edits[0].get("replace") or "").strip()
                    if not replacement_body:
                        return {"error": "No edits applied — blank FIND block had no replacement text"}
                    updated_content = _coerce_email_document_content(doc.current_content or "", replacement_body)
                    applied = 1
                    skipped = max(0, len(edits) - 1)
                    doc.language = "email"
                    missing_id = _missing_document_upload(owner, updated_content)
                    if missing_id:
                        return {
                            "error": f"Referenced upload is no longer available: {missing_id}",
                            "exit_code": 1,
                        }
                    new_ver = doc.version_count + 1
                    ver = DocumentVersion(
                        id=str(uuid.uuid4()),
                        document_id=target_id,
                        version_number=new_ver,
                        content=updated_content,
                        summary=f"Edited email body by {_who_wrote()}",
                        source="ai",
                    )
                    moved = (doc.current_content or "") != updated_content
                    doc.current_content = updated_content
                    doc.version_count = new_ver
                    after_agent_edit(doc)   # `B1325`: no longer only the person's text
                    db.add(ver)
                    db.commit()
                    if moved:
                        _document_updated(doc, owner)   # `B1862`
                    return {
                        "action": "edit",
                        "doc_id": target_id,
                        "title": doc.title,
                        "language": doc.language,
                        "content": updated_content,
                        "version": new_ver,
                        "applied": applied,
                        "skipped": skipped,
                    }
                return {"error": "No edits applied — FIND text cannot be blank"}

            updated_content = doc.current_content
            applied = 0
            skipped = 0
            for edit in edits:
                _find = edit["find"]
                if _find in updated_content:
                    updated_content = updated_content.replace(_find, edit["replace"], 1)
                    applied += 1
                else:
                    # Defensive: the active-doc context shows a "N\t" line-number
                    # gutter for reference. Weaker models sometimes copy that prefix
                    # into FIND. If the exact match failed, retry with a leading
                    # "<digits><tab>" stripped from each FIND line — but only use it
                    # when that stripped form actually matches, so we never corrupt a
                    # legitimately tab-prefixed document.
                    _stripped = "\n".join(re.sub(r"^\d+\t", "", _l) for _l in _find.split("\n"))
                    if _stripped != _find and _stripped in updated_content:
                        updated_content = updated_content.replace(_stripped, edit["replace"], 1)
                        applied += 1
                        logger.info("edit_document: matched after stripping line-number gutter from FIND")
                    else:
                        logger.warning(f"edit_document: FIND text not found, skipping: {_find[:80]!r}")
                        skipped += 1

            if applied == 0:
                return {"error": f"No edits applied — none of the FIND blocks matched the document content (skipped {skipped})"}

            missing_id = _missing_document_upload(owner, updated_content)
            if missing_id:
                return {
                    "error": f"Referenced upload is no longer available: {missing_id}",
                    "exit_code": 1,
                }

            if _pdf_source_upload_id(doc.current_content or ""):
                return _create_pdf_text_derivative(
                    db,
                    source_doc=doc,
                    content=updated_content,
                    owner=owner,
                    summary=f"Created from PDF edit by {_who_wrote()} ({applied} edit(s))",
                )

            new_ver = doc.version_count + 1
            ver = DocumentVersion(
                id=str(uuid.uuid4()),
                document_id=target_id,
                version_number=new_ver,
                content=updated_content,
                summary=f"Edited by {_who_wrote()} ({applied} edit(s))",
                source="ai",
            )
            moved = (doc.current_content or "") != updated_content
            doc.current_content = updated_content
            doc.version_count = new_ver
            after_agent_edit(doc)   # `B1325`: no longer only the person's text
            db.add(ver)
            db.commit()
            if known_text(target_id) is not None:
                note_known(target_id, updated_content)   # `B2592`: it knows its own edit
            if moved:
                _document_updated(doc, owner)   # `B1862`

            return {
                "action": "edit",
                "doc_id": target_id,
                "title": doc.title,
                "language": doc.language,
                "content": updated_content,
                "version": new_ver,
                "applied": applied,
                "skipped": skipped,
            }
        except Exception as e:
            db.rollback()
            return {"error": f"Failed to edit document: {e}"}
        finally:
            db.close()

class SuggestDocumentTool:
    async def execute(self, content: str, ctx: dict) -> Dict:
        """Create inline suggestions for the active document WITHOUT modifying it."""
        from src.database import SessionLocal, Document

        target_id = document_in_hand(ctx)  # `B1599`: this turn's, not the process's
        owner = ctx.get("owner")

        if not target_id:
            return {"error": "No active document to suggest on"}

        suggestions = parse_suggest_blocks(content)
        if not suggestions:
            return {"error": "No valid <<<FIND>>>...<<<SUGGEST>>>...<<<REASON>>>...<<<END>>> blocks found"}

        db = SessionLocal()
        try:
            doc = _get_owned_document(db, Document, target_id, owner)
            if not doc:
                return {"error": f"Document {target_id} not found"}

            version_error = _approved_document_version_error(doc, ctx)
            if version_error:
                return version_error

            # Validate that FIND text exists in document
            valid = []
            for s in suggestions:
                if s["find"] in doc.current_content:
                    valid.append(s)
                else:
                    logger.warning(f"suggest_document: FIND text not found, skipping: {s['find'][:80]!r}")

            if not valid:
                return {"error": "No suggestions matched the document content"}

            return {
                "action": "suggest",
                "doc_id": target_id,
                "suggestions": valid,
                "count": len(valid),
            }
        finally:
            db.close()


# ---------------------------------------------------------------------------
# `P21-02` — the agent organises documents with the library's own folders
# ---------------------------------------------------------------------------
#
# Every action here calls `src/document_folders.py`, the module the library's
# routes call, so the agent gets the routes' owner scope and the routes'
# refusals in the routes' words (`Law 7`). What this layer adds is the two
# things only an agent needs: the plan-before-bulk rule, and a tool card that
# lists every change so a person can put any of it back by hand.

FOLDER_ACTIONS = frozenset({
    "list_folders", "create_folder", "rename_folder", "move_folder", "move",
    "remove_folder", "reorganise", "apply_plan",
})
#: The most changes one call may make, so its card can list every one of them
#: inside the 10,000-character tool-output cap (`MAX_OUTPUT_CHARS`). Measured:
#: a listed change is 40–90 characters, so 100 of them is under 9,000.
MAX_CHANGES_PER_CALL = 100


def _folder_action(action) -> str:
    """Normalised the way `src/tool_capabilities._action_from_content` reads it,
    so the action the approval card classified is the action that runs. The
    one alias is the spelling models reach for first; it is in that module's
    `_ACTION_ALIASES` too."""
    name = str(action or "").strip().replace("-", "_").casefold()
    return "reorganise" if name == "reorganize" else name


def _change_lines(changes) -> str:
    from src.document_folders import describe_change
    return "\n".join("- " + describe_change(c) for c in changes)


def _list_folders_reply(db, owner) -> Dict:
    from src.document_folders import list_folders
    out = list_folders(db, owner)
    folders = out["folders"]
    if not folders:
        return {"response": (f"No folders yet — all {out['all']} document(s) are Unfiled. "
                             "Make one with action='create_folder'."),
                "folders": [], "unfiled": out["unfiled"], "exit_code": 0}
    lines = []
    for f in folders:
        if f["total"] == 0:
            size = "empty"
        elif f["count"] == f["total"]:
            size = f"{f['total']} document(s)"
        else:
            size = f"{f['total']} document(s), {f['count']} directly inside"
        lines.append(f"{'  ' * f['depth']}- {f['path']} — {size}")
    header = (f"{len(folders)} folder(s); {out['unfiled']} document(s) are Unfiled. "
              "Use the full path shown as `folder` or `to`:")
    return {"response": header + "\n" + "\n".join(lines),
            "folders": folders, "unfiled": out["unfiled"], "exit_code": 0}


def _manage_folders(db, owner: Optional[str], session_id: Optional[str],
                    action: str, args: dict, *, reasons: Optional[Dict[str, str]] = None,
                    note: str = "") -> Dict:
    """Run one folder action, a reorganisation, a delete or `apply_plan`.

    `B994`: `delete` and `tidy` come through here too, as `delete` steps, so a
    delete is planned, sealed, shown and applied by the same code as a big
    move. `reasons` (document id → why) is what the tidy rules said about each
    document, put on the card's line for it; `note` is said after the list.
    """
    from src import document_folders as F

    if not owner:
        # The same answer the tool's other actions give an owner-less call:
        # nothing is anybody's, so there is nothing to file.
        if action == "delete":
            return {"error": "Documents belong to a signed-in person, and this call has "
                             "none. Nothing was deleted.", "exit_code": 1}
        return {"error": "Folders belong to a signed-in person, and this call has none.",
                "exit_code": 1}
    if action == "list_folders":
        return _list_folders_reply(db, owner)

    if action == "apply_plan":
        try:
            out = F.apply_plan(db, owner, session_id, args.get("plan_id"))
        except F.FolderError as e:
            db.rollback()
            return {"error": e.message, "exit_code": 1}
        db.commit()
        changes = out["changes"]
        F.forget_deleted(changes)
        return {
            "response": (f"Applied the plan — {F.summarize_changes(changes, past=True)}:\n"
                         f"{_change_lines(changes)}\n"
                         + _undo_hint(changes)),
            "outcome": "applied",
            "changes": F.shown_changes(changes),
            "exit_code": 0,
        }

    if action == "reorganise":
        steps = args.get("steps")
    else:
        steps = [dict(args, action=action)]
    try:
        changes = F.run_steps(db, owner, steps)
    except F.FolderError as e:
        db.rollback()
        return {"error": e.message, "exit_code": 1}

    counted = F.counted_changes(changes)
    if len(counted) > MAX_CHANGES_PER_CALL:
        db.rollback()
        return {"error": (f"That is {len(counted)} changes in one call; at most "
                          f"{MAX_CHANGES_PER_CALL}, so every one can be listed for the "
                          "person. Split it into smaller reorganisations."),
                "exit_code": 1}
    for c in changes:
        if reasons and c.get("id") in reasons and c.get("change") == "deleted":
            c["reason"] = reasons[c["id"]]

    if F.needs_plan(changes):
        db.rollback()   # nothing happens until the person says so
        summary = F.summarize_changes(changes)
        why = ("a delete can't be undone, so it waits for the person's OK"
               if F.deletes(changes) else
               f"more than {F.PLAN_THRESHOLD} changes at once, so it waits for the "
               "person's OK")
        if not session_id:
            return {"error": (f"This {summary} — {why}, and there is no chat to ask them "
                              "in. Nothing was changed."
                              + ("" if F.deletes(changes) else " Do it in smaller steps.")),
                    "exit_code": 1}
        plan = F.propose_plan(owner, session_id, steps, changes)
        return {
            "response": (
                f"Nothing has changed yet. This {summary} — {why}:\n"
                f"{_change_lines(changes)}\n"
                + (f"{note}\n" if note else "")
                + f"If they choose \"{F.PLAN_APPROVE_LABEL}\", call manage_documents with "
                f"{{\"action\": \"apply_plan\", \"plan_id\": \"{plan.plan_id}\"}}. "
                "Any other answer means leave everything as it is."
            ),
            "outcome": "planned",
            "plan_id": plan.plan_id,
            "changes": F.shown_changes(changes),
            # The card every tool result can raise (`agent_loop`, `ask_user`):
            # it ends the turn, and the person's choice is the next message —
            # which is where `apply_plan` reads it from.
            "ask_user": {
                "question": F.plan_question(changes),
                "options": [
                    {"label": F.PLAN_APPROVE_LABEL,
                     "description": "Make every change listed on the card above"},
                    {"label": F.PLAN_DECLINE_LABEL,
                     "description": "Leave every document where it is"},
                ],
                "multi": False,
            },
            "exit_code": 0,
        }

    db.commit()
    F.forget_deleted(changes)
    if not changes:
        return {"response": "Nothing changed — everything is already where you asked.",
                "outcome": "unchanged", "changes": [], "exit_code": 0}
    return {
        "response": (f"Done — {F.summarize_changes(changes, past=True)}:\n"
                     f"{_change_lines(changes)}\n"
                     + _undo_hint(changes)),
        "outcome": "applied",
        "changes": F.shown_changes(changes),
        "exit_code": 0,
    }


def _undo_hint(changes) -> str:
    """What a person can do about the card's list. A delete has no way back,
    and "move it back" under one would promise what the library can't do."""
    gone = any(c.get("change") == "deleted" for c in changes)
    rest = any(c.get("change") not in ("created", "deleted") for c in changes)
    if not gone:
        return "To undo any of it, move it back in the library."
    return ("Deleted documents can't be brought back from the library"
            + ("; the rest can be put back by hand there." if rest else "."))


def _tidy(db, owner: Optional[str], session_id: Optional[str]) -> Dict:
    """`B994`. The agent's tidy, shown first: the rules' list becomes a plan.

    Before this, `manage_documents tidy` called `run_document_tidy`, which
    hard-deleted everything its rules named in one call with nothing shown —
    while the library's own Tidy button asks first (`P9-10`). Now the same rules
    (`document_actions.tidy_verdicts`, the scheduled action's) are read, and
    what they name is a plan of `delete` steps: each document on its own line
    with the reason, the `ask_user` card, and nothing deleted until the person
    chooses "Apply the plan". The delete is the library's own (`is_active`
    false), the delete every other agent action makes.

    Scope: the caller's own documents, and only the live ones — already-deleted
    rows are nothing a person can see or approve. An owner-less call is refused;
    it used to tidy every document in the database (`run_document_tidy("")`).
    """
    from core.database import Document
    from src.document_actions import tidy_reasons

    if not owner:
        return {"error": "Documents belong to a signed-in person, and this call has none. "
                         "Nothing was deleted.", "exit_code": 1}
    q = db.query(Document).filter(Document.is_active == True)  # noqa: E712 — SQL
    docs = _owned_document_query(q, Document, owner).all()
    # `B1006`: the scheduled tidy reads the verdicts the same way (`Law 7`).
    # `B1019`: and a document the person kept when it asked is left out of
    # both, and said to be.
    kept: list = []
    reasons: Dict[str, str] = tidy_reasons(docs, kept=kept)
    kept_line = (f"{len(kept)} you chose to keep when Documents Tidy asked "
                 f"{'is' if len(kept) == 1 else 'are'} left out.") if kept else ""
    if not reasons:
        if kept:
            return {"response": (f"Nothing to tidy — of your {len(docs)} document(s), the "
                                 f"only ones that look like clutter are the {len(kept)} you "
                                 "chose to keep when Documents Tidy asked."),
                    "outcome": "unchanged", "changes": [], "exit_code": 0}
        return {"response": (f"Nothing to tidy — none of your {len(docs)} document(s) is "
                             "empty, a throwaway or a duplicate."),
                "outcome": "unchanged", "changes": [], "exit_code": 0}
    ids = list(reasons)
    note = kept_line
    if len(ids) > MAX_CHANGES_PER_CALL:
        note = (f"That is the first {MAX_CHANGES_PER_CALL} of {len(ids)}; tidy again after "
                "this to see the rest." + (f" {kept_line}" if kept_line else ""))
        ids = ids[:MAX_CHANGES_PER_CALL]
    return _manage_folders(db, owner, session_id, "delete", {"document_ids": ids},
                           reasons=reasons, note=note)


# ---------------------------------------------------------------------------
# Document management tool (delete, list, organize)
# ---------------------------------------------------------------------------
class ManageDocumentTool:
    async def execute(self, content: str, ctx: dict) -> Dict:
        """Manage documents: list, read/view/open, delete, tidy.

        Output format mirrors `manage_session`: list rows include a
        clickable `[Title](#document-<id>)` anchor + relative timestamps
        so the user can click straight from chat to open the editor.
        """
        from core.database import SessionLocal, Document
        from datetime import datetime, timezone

        owner = ctx.get("owner")

        try:
            args = _parse_tool_args(content)
        except ValueError:
            return {"error": "Invalid JSON arguments", "exit_code": 1}

        action = args.get("action", "list")
        db = SessionLocal()

        def _rel(ts):
            if not ts:
                return 'never'
            try:
                now = datetime.now(timezone.utc) if ts.tzinfo is not None else utcnow_naive()
                diff = (now - ts).total_seconds()
            except Exception:
                return 'unknown'
            if diff < 60: return 'just now'
            if diff < 3600: return f'{int(diff / 60)}m ago'
            if diff < 86400: return f'{int(diff / 3600)}h ago'
            if diff < 86400 * 7: return f'{int(diff / 86400)}d ago'
            return ts.strftime('%Y-%m-%d')

        try:
            if action == "list":
                q = db.query(Document).filter(Document.is_active == True)
                q = _owned_document_query(q, Document, owner)
                if args.get("search"):
                    # `P21-04`: every word must match the title, the folder path
                    # or the name of the file it was made from — the library's
                    # own rule, so "board pack acme" finds what the person sees
                    # under that name in that folder, words in any order.
                    # `B1995`: and literally, as the library reads it: `%` and
                    # `_` in a word are not wildcards.
                    from src.session_search import escape_like_pattern
                    for tok in str(args["search"]).split():
                        term = f"%{escape_like_pattern(tok)}%"
                        q = q.filter(Document.title.ilike(term, escape="\\")
                                     | Document.folder.ilike(term, escape="\\")
                                     | Document.source_name.ilike(term, escape="\\"))
                if args.get("language"):
                    q = q.filter(Document.language == args["language"])
                # `P21-02`. One folder (`folder`), or the Unfiled ones (`unfiled`).
                where_txt = ""
                if args.get("unfiled"):
                    from sqlalchemy import or_ as _or
                    q = q.filter(_or(Document.folder.is_(None), Document.folder == ""))
                    where_txt = " in Unfiled"
                elif args.get("folder"):
                    from src.document_folders import FolderError, normalize_folder_path
                    try:
                        wanted = normalize_folder_path(args["folder"])
                    except FolderError as e:
                        return {"error": e.message, "exit_code": 1}
                    if wanted:
                        q = q.filter(Document.folder == wanted)
                        where_txt = f" in {wanted}"
                docs = q.order_by(Document.updated_at.desc()).limit(args.get("limit", 50)).all()
                if not docs:
                    msg = ("No documents found" + where_txt
                           + (f" matching '{args['search']}'" if args.get("search") else "") + ".")
                    return {"response": msg, "documents": [], "exit_code": 0}
                lines = []
                items = []
                for i, d in enumerate(docs):
                    size = len(d.current_content or "")
                    lang = d.language or "text"
                    ts = getattr(d, 'updated_at', None) or getattr(d, 'created_at', None)
                    marker = " ← most recent" if i == 0 else ""
                    folder = getattr(d, "folder", None) or None
                    place = f", in {folder}" if folder else ""
                    # `P21-03`: the file it was made from, as its owner named
                    # it, so "the board pack I sent you" can be matched to the
                    # file and not only to the title.
                    source = getattr(d, "source_name", None)
                    from_file = f", from `{source}`" if source else ""
                    lines.append(
                        f"- [{d.title}](#document-{d.id}) — {lang}, {size} chars{from_file}, updated {_rel(ts)}{place}{marker}"
                    )
                    items.append({"id": d.id, "title": d.title, "language": lang, "size": size,
                                  "folder": folder, "source_name": source})
                header = f"Found {len(docs)} document(s), sorted most-recent first. Click a title to open:"
                return {
                    "response": header + "\n" + "\n".join(lines),
                    "documents": items,
                    "exit_code": 0,
                }

            elif action in ("read", "view", "open", "get"):
                doc_id = args.get("document_id") or args.get("id") or args.get("uid")
                if not doc_id:
                    return {"error": "Need document_id (use action=list to find one)", "exit_code": 1}
                doc = _get_owned_document(db, Document, doc_id, owner, active_only=True)
                if not doc:
                    return {"error": f"Document '{doc_id}' not found", "exit_code": 1}
                _took_up(doc.id)  # `B1599`: the document this turn now has in hand
                body = doc.current_content or ""
                try:
                    preview_limit = max(1, min(int(args.get("limit", MAX_READ_CHARS)), MAX_READ_CHARS))
                except (TypeError, ValueError):
                    preview_limit = MAX_READ_CHARS
                try:
                    offset = max(0, int(args.get("offset", 0) or 0))
                except (TypeError, ValueError):
                    offset = 0
                offset = min(offset, len(body))
                end = min(offset + preview_limit, len(body))
                truncated = end < len(body)
                preview = body[offset:end]
                if truncated:
                    preview += f"\n... (truncated, {len(body)} chars total; next_offset={end})"
                anchor = f"[{doc.title}](#document-{doc.id})"
                return {
                    "response": f"{anchor} — click to open in editor.\n\n```{doc.language or ''}\n{preview}\n```",
                    "document": {
                        "id": doc.id,
                        "title": doc.title,
                        "source_name": getattr(doc, "source_name", None),  # `P21-03`
                        "language": doc.language,
                        "size": len(body),
                        "content": preview,
                        "truncated": truncated,
                        "offset": offset,
                        "next_offset": end if truncated else None,
                    },
                    "exit_code": 0,
                }

            elif action == "delete":
                # `B993`. A delete names its document, or means the open one —
                # never "whichever was edited last". The fallback this replaced
                # turned a typo'd or stale id into deleting a different
                # document and reporting it as done.
                many = args.get("document_ids")
                if isinstance(many, (list, tuple)) and many:
                    ids = list(many)
                else:
                    named = args.get("document_id") or args.get("id") or args.get("uid")
                    doc_id = named or document_in_hand(ctx)  # `B1599`
                    doc = _get_owned_document(db, Document, doc_id, owner, active_only=True) if doc_id else None
                    if not doc and named:
                        return {"error": f"Document '{named}' not found. Nothing was deleted; "
                                         "list the documents to find its id.", "exit_code": 1}
                    if not doc:
                        return {"error": "Say which document to delete (its id). Nothing was "
                                         "deleted.", "exit_code": 1}
                    # The plan holds this id, never "the open one": the open
                    # document may be another by the time the person answers.
                    ids = [doc.id]
                # `B994` (`D-2026-10-01-02`). Asks first, even for one: a plan
                # of the documents, the card, and nothing deleted until the
                # person chooses "Apply the plan" (`document_folders.needs_plan`).
                return _manage_folders(db, owner, ctx.get("session_id"), "delete",
                                       {"document_ids": ids})

            elif action == "tidy":
                return _tidy(db, owner, ctx.get("session_id"))

            elif _folder_action(action) in FOLDER_ACTIONS:
                return _manage_folders(db, owner, ctx.get("session_id"),
                                       _folder_action(action), args)

            else:
                return {"error": f"Unknown action: {action}", "exit_code": 1}
        except Exception as e:
            logger.error(f"manage_documents error: {e}")
            return {"error": str(e), "exit_code": 1}
        finally:
            db.close()
