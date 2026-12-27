# SPDX-License-Identifier: AGPL-3.0-or-later
"""
casual_signal.py

One regex pair and one predicate: is this message a short greeting or slang
with no request in it? `B823`, and `D-2026-09-09-01`'s *"one regex, one bit,
per turn"* made literal.

Until `B823` this pair and its predicate existed twice, byte for byte, in
`src/agent_loop.py` and `routes/chat_helpers.py`. The two copies gate
different things — the loop's decides whether a turn inherits stale context
for tool retrieval, the route's decides whether memory, skills, RAG and docs
are pulled — so the day somebody widened the blocklist in one of them (a new
tool noun, the likeliest edit there is) the product would have suppressed
skills for a message it still pulled memory for, and nothing would have
failed. `Law 14`: this module is the one copy, a leaf like
`src/memory_edges.py` and `src/memory_style.py`, and both callers import it.

`src/memory_style.py` keeps its own narrower `_GREETING` on purpose and says
why: this blocklist is about tool nouns, which is a different question with a
different right answer. Do not fold it in here.

Nothing here imports anything from the app, so either caller can import it
without a cycle.
"""

import re

# A greeting is a greeting in any language, and the list below is openings only:
# what follows one is judged by `_is_casual_low_signal`, not by the language.
_CASUAL_OPENING_RE = re.compile(
    r"^[\W_]*(?:(?:h+i+|hey+|hello+|yo+|sup+|what'?s up|wass?up|hiya|howdy|"
    r"lol|lmao|haha+|hehe+|thanks?|thank you|ty|thx|cheers|idk|dunno|meh|bruh|bro|"
    r"greetings|good\s+(?:morning|afternoon|evening|night|day))|"
    r"how(?:\s+are|'?s)\s+(?:you|it going|things)|are you there|anyone there|test(?:ing)?(?=[\W\d_]*$)|"
    r"hol(?:a|i)|buen[oa]s?(?:\s+(?:d[ií]as?|tardes|noches))?|gracias|"
    r"ol[aá]|oi|bo[am]\s+(?:dia|tarde|noite)|obrigad[oa]|"
    r"bonjour|bonsoir|salut|coucou|merci|"
    r"hallo+|guten\s+(?:morgen|tag|abend)|servus|moin|danke|"
    r"ciao|buon\s*(?:giorno|asera)|salve|grazie|"
    r"hoi|goede?(?:morgen|middag|navond)|bedankt|hej(?:ka)?|hei|tack|"
    r"cze[sś][cć]|dzie[nń]\s+dobry|dzi[eę]kuj[eę]|ahoj|dobr[yý]\s+den|"
    r"merhaba|selam|te[sş]ekk[uü]rler|xin\s+ch[aà]o|namaste|"
    r"halo|selamat\s+(?:pagi|siang|sore|malam)|terima\s+kasih|"
    r"привет|здравствуй(?:те)?|добр(?:ый|ое|ого)\s+(?:день|утро|вечер)|спасибо|"
    r"привіт|дякую|γεια(?:\s+σου)?|καλημέρα|"
    r"مرحبا|السلام عليكم|شكرا|שלום|תודה|नमस्ते|धन्यवाद|"
    r"こんにちは|こんばんは|おはよう(?:ございます)?|ありがとう(?:ございます)?|"
    r"你好|您好|早上好|谢谢|謝謝|안녕(?:하세요)?|감사합니다)(?!\w)(?P<tail>.*)$",
    re.IGNORECASE | re.DOTALL,
)
_CASUAL_BLOCKLIST_RE = re.compile(
    r"\b(?:cookbook|serve|serving|launch|start|vllm|sglang|llama\.?cpp|ollama|"
    r"download|model|email|mail|document|doc|note|calendar|task|search|web|research|"
    r"file|folder|repo|git|setting|endpoint|api|token|mcp)s?\b",
    re.IGNORECASE,
)

#: Words that ask for nothing: a form of address, a "how are you", or the
#: "quick question" people send ahead of the question itself. "it", "this" and
#: "here" are not among them: they point at something, the open document or the
#: thing just talked about, and a greeting points at nothing.
_SMALL_TALK_WORDS = frozenset("""
    a again all amiga amigo amigos an and anyone are back bro bruh buddy bud can could dear
    doing dude everybody everyone fine folks for friend friends going good got great guys
    have help helping how how's hows i i'm im is just lot lots man mate me
    much nice ok okay one pal please question questions quick real saying so team thank thanks
    that's the there things to todos tous up very well what's whats with world y'all ya yall you
    your zusammen tout le monde
""".split())
_SMALL_TALK_MAX_WORDS = 8
#: Names a chat model is called by, however they are typed.
_ASSISTANT_NAMES = frozenset("ai apollo assistant bot chatgpt claude gemini gemma gpt llama mistral pantheon qwen".split())


def _is_casual_low_signal(text: str) -> bool:
    """True for a greeting, thanks or slang that carries no request, in any
    language: such a turn should neither inherit stale context for tool
    retrieval (the loop) nor pull memory, skills, RAG or docs (the chat route).

    What follows the opening may be any number of small-talk words ("hey, how
    are you?", "hi there, quick question"). One other word is let through where
    it is the way people address someone ("hey Sam", "hola Marta"): in a tail of
    one or two words, written as a name, and not a question. "hey plex" and
    "hello, reminders?" are left to the full path, because the two mistakes do
    not cost the same: a greeting read as a request costs some tokens, and a
    request read as a greeting is answered with nothing to do it with."""
    s = str(text or "").strip()
    m = _CASUAL_OPENING_RE.match(s)
    if not m:
        return False
    tail = m.group("tail") or ""
    if _CASUAL_BLOCKLIST_RE.search(tail):
        return False
    words = re.findall(r"[^\W_][\w'’-]*", tail)
    if len(words) > _SMALL_TALK_MAX_WORDS:
        return False
    other = [w for w in words if w.lower().replace("’", "'") not in _SMALL_TALK_WORDS]
    if not other:
        return True
    name = other[0]
    return (len(other) == 1 and len(words) <= 2 and not re.search(r"[?؟？]", tail)
            and (name.lower() in _ASSISTANT_NAMES or (name[:1].isupper() and not (name.isupper() and len(name) > 1))))


def after_greeting(text: str) -> str:
    """What is left of `text` once the greeting it opens with is taken off, or
    all of it where it opens with none: "hi, go on" is "go on"."""
    s = str(text or "").strip()
    m = _CASUAL_OPENING_RE.match(s)
    return re.sub(r"^[\W_]+", "", m.group("tail")) if m else s
