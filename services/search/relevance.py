# SPDX-License-Identifier: AGPL-3.0-or-later
"""Is this result about what was asked? (`B3080`, `B3081`)

`ranking.rank_search_results` only sorts, and a page that shares one word with
the query was still handed on: a question about a server got restaurant pages,
because an engine that is throttled, or that reads only a query's first word
(SearXNG's Bing did, searxng PR 6671), answers "server" and nothing else.
`ranking.relevance_report` measured that, and nothing acted on it.

This module acts on it, in three steps every search shares:

- ``judge`` keeps the results that are about the query and names the ones that
  are not. One that does not say either way is read before it is dropped. A
  short query has more than one meaning, so for one the words of the
  conversation decide between them, and only here: they are compared on this
  machine and are never sent.
- ``sharpen`` words one better query when what came back was mostly about
  something else: the words the results missed go first (what an engine that
  reads the first word needs), or, for a query of a word or two, the words that
  stand next to it in the conversation ("rack server", "spring boot").
- ``keep_private`` takes out of a query what must not leave the machine: an
  address, a key, a home path, a machine named on the person's own map. What
  the person typed in this message is theirs to send and stays.

No list of subjects and no list of meanings: "server" is one word among all
the others here. The words come from the query, the results and the
conversation.
"""

from __future__ import annotations

import logging
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import unquote, urlparse

from .query import FRESH_TERMS, is_news_query
from .ranking import _FILLER_TERMS

logger = logging.getLogger(__name__)

# How much of the conversation is read, newest last.
CONTEXT_CHARS = 6000
# A result with less text than this is judged on its title and address, and
# read before it is dropped.
_THIN_TEXT = 40
# How much of the best page's words, by weight, a page needs to stay beside it.
# At 0.25 the pages of three real result lists (titles alone) were kept 20 of
# 21; at 0.5, 9 of 21, for one point more on the fixed set.
_SHARE_OF_BEST = 0.25
# How much of a page that was read says what it is about, and how much of it is
# looked through for the name of the thing.
_OPENING = 3000
_WHOLE = 60000
# How many words of it are one passage.
_PASSAGE = 60

_OPERATOR = re.compile(r"(?<!\S)-?(?:site|filetype|intitle|inurl|before|after):\S+", re.I)
# A word, and a compound that carries a digit ("G292-Z20", "3.14", "rtx-5090")
# as one word: its halves mean nothing by themselves.
_WORD = re.compile(r"[^\W_]+(?:[-./+][^\W_]+)*[+#]*", re.UNICODE)
# Scripts written without spaces: a run of them is read as pairs of characters.
_UNSPACED = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\u0e00-\u0e7f]")


# A number and its unit. Units are the same few in every subject.
_MEASURE = re.compile(
    r"\d+(?:[.,]\d+)?(?:st|nd|rd|th|s|k|m|g|t|[kmgt]i?b|[kmgt]bps|[kmg]?bit|gbe|[kmg]?hz|[mk]?wh?|[mk]?v|m?ah?"
    r"|[nmck]m|m[lgsh2]|kg|kmh|mph|l|lbs?|oz|ft|in|inch|yd|h|hrs?|mins?|secs?|pm|am|fps|rpm|dpi|px|p|u|c|f|d|y|yrs?|db|psi|bar|cc|ppm|usd|eur)"
    r"|\d{1,2}x", re.I)


def words_of(text: str) -> List[str]:
    """The words of ``text`` as they stand, compounds without a digit split."""
    out = []
    for m in _WORD.finditer(text or ""):
        w = m.group(0)
        if any(c.isdigit() for c in w) or not re.search(r"[-./+]\w", w):
            out.append(w)
        else:
            out.extend(p for p in re.split(r"[-./+]", w) if p)
    return out


def key_of(word: str) -> str:
    """One spelling for one word: "GPUs" and "gpu", "G292-Z20" and "g292z20"."""
    w = word.lower()
    if any(c.isdigit() for c in w):
        return re.sub(r"[-./]", "", w)
    from src.text_stemmer import stem
    return stem(w) if w.isascii() and w.isalpha() else w


def keys_of(text: str) -> List[str]:
    out = []
    for w in words_of(text):
        if _UNSPACED.search(w):
            out.extend(w[i:i + 2] for i in range(max(1, len(w) - 1)))
        else:
            out.append(key_of(w))
    return out


def is_name(word: str) -> bool:
    """A model or part number: letters and digits in one word ("R630",
    "G292-Z20", "qwen3.8-27b"). It names one thing, so a page that carries it
    is about it. An amount ("256GB"), a size ("8x") or a date ("20th") is a
    number with its unit and names nothing; "455R" and "7950X" are names."""
    return (len(word) >= 3 and any(c.isdigit() for c in word) and any(c.isalpha() for c in word)
            and not _MEASURE.fullmatch(word))


def _weak(word: str) -> bool:
    """A year or a small number: a word of the query that says no subject.
    "5090" and "7532" are part of a product's name and do."""
    bare = word.replace(".", "").replace(",", "")
    return bare.isdigit() and (len(bare) <= 2 or bool(re.fullmatch(r"(?:19|20)\d\d", bare)))


def query_words(query: str) -> List[str]:
    """The words that say what ``query`` is about, in order, once each."""
    text = _OPERATOR.sub(" ", query or "")
    # "news" and "latest" say how fresh, not about what.
    skip = _FILLER_TERMS | FRESH_TERMS
    seen, out = set(), []
    for w in words_of(text):
        k = key_of(w)
        if w.lower() in skip or _weak(w) or k in seen or (len(w) == 1 and w.isascii() and not w.isupper()):
            continue
        seen.add(k)
        out.append(w)
    return out


def _query_keys(query: str) -> List[str]:
    seen, out = set(), []
    for w in query_words(query):
        for k in ([w[i:i + 2] for i in range(max(1, len(w) - 1))] if _UNSPACED.search(w) else [key_of(w)]):
            if k not in seen:
                seen.add(k)
                out.append(k)
    return out


class _Reading:
    """What one result says about itself: title, snippet and address."""

    __slots__ = ("keys", "joined", "host", "thin", "bare", "page", "outside", "numbers", "titled")

    def __init__(self, result: Dict, page: str = ""):
        title = str(result.get("title") or "")
        snippet = str(result.get("snippet") or "")
        try:
            parts = urlparse(str(result.get("url") or ""))
            self.host = re.sub(r"[^a-z0-9]", "", (parts.netloc or "").lower())
            path = unquote(parts.path or "")
        except ValueError:
            self.host, path = "", ""
        text = " ".join((title, snippet, re.sub(r"[_/+-]", " ", path), path, page[:_OPENING]))
        self.keys = set(keys_of(text))
        # "Wi-Fi" for "wifi", "Post greSQL" for "postgresql".
        self.joined = re.sub(r"[^a-z0-9]+", "", f"{title} {path}".lower())
        self.bare = len(snippet) < _THIN_TEXT
        self.thin = len(snippet) + len(page) < _THIN_TEXT
        self.page = keys_of(page[:_WHOLE])
        self.outside = set(keys_of(" ".join((title, snippet, path)))) if page else set()
        # A page can come to the thing's name after its contents list, so names
        # are looked for all the way down.
        self.numbers = {key_of(w) for w in words_of(page[:_WHOLE]) if is_name(w)}
        self.titled = {key_of(w) for w in words_of(title) if is_name(w) and sum(c.isdigit() for c in w) >= 2}

    @property
    def read(self) -> bool:
        return bool(self.page)

    def has(self, key: str) -> bool:
        if key in self.keys:
            return True
        if len(key) >= 4 and key.isascii():
            if key in self.host or key in self.joined:
                return True
            return any(_same(key, k) for k in self.keys)
        return False

    def about(self, keys: Sequence[str], need: int, most: int) -> bool:
        """Is this page, which was read, about ``keys``: ``need`` of them in its
        title and summary, or ``most`` of them there and in one passage. A page
        is long enough to hold any three words somewhere; a passage about the
        thing holds them side by side, on page one or at the end."""
        at = {k: {p for p in set(self.page) if p == k or _same(k, p)} for k in keys if k not in self.outside}
        best, half, said = 0, _PASSAGE // 2, len(keys) - len(at)
        if said >= need:
            return True
        for i in range(0, max(1, len(self.page) - half), half):
            here = set(self.page[i:i + _PASSAGE])
            best = max(best, sum(1 for forms in at.values() if forms & here))
        return said + best >= most


def _same(key: str, k: str) -> bool:
    """"postgres" and "postgresql", "kubernetes" and "kubernete"."""
    return len(key) >= 5 and key.isascii() and (k.startswith(key) or (len(k) >= 5 and key.startswith(k)))


def _needed(n: int) -> int:
    """How many of a query's ``n`` words a page about it carries."""
    if n <= 1:
        return n
    return 2 if n <= 7 else round(n * 0.34)


# ----------------------------------------------------------------------
# The conversation, read here and never sent
# ----------------------------------------------------------------------

def _context_keys(context: str, leave_out: Iterable[str]) -> Counter:
    from src.memory_retrieval import STOPWORDS
    out: Counter = Counter()
    skip = set(leave_out)
    for w in words_of((context or "")[-CONTEXT_CHARS:]):
        low = w.lower()
        if len(w) < 3 or low in STOPWORDS or low in _FILLER_TERMS or low in FRESH_TERMS or _weak(w):
            continue
        k = key_of(w)
        if k not in skip:
            out[k] += 1
    return out


@dataclass
class Judgement:
    """``kept`` and ``dropped`` are the caller's own rows, in their order."""
    kept: List[Dict] = field(default_factory=list)
    dropped: List[Dict] = field(default_factory=list)
    #: Rows with a title, no text and none of the query's words: "Council
    #: minutes" may hold the answer, and only the page can say.
    unsure: List[Dict] = field(default_factory=list)
    #: Rows whose title and text do not say either way: the engine gave them
    #: for a name they do not mention, or they hold none of the query's words
    #: ("homelab: The bare metal in my basement" for a server's part number).
    #: Read before they are dropped, and not shown unread.
    silent: List[Dict] = field(default_factory=list)
    #: The query's words no result carried.
    missing: List[str] = field(default_factory=list)
    #: Too little came back about the subject for one search to stand on.
    poor: bool = False


def judge(query: str, results: Sequence[Dict], context: str = "",
          pages: Optional[Dict[str, str]] = None, also: str = "") -> Judgement:
    """Split ``results`` into the ones about ``query`` and the ones that are not.

    ``context``: the conversation the query came from. ``pages``: ``{url:
    text}`` for results already read; a page's opening then counts as well.
    ``also``: a second wording (a research question beside one of its queries);
    a result about either is kept.
    """
    rows = [r for r in (results or []) if isinstance(r, dict)]
    j = Judgement()
    if not rows:
        j.poor = True
        return j
    keys = _query_keys(query)
    if not keys:
        j.kept = rows
        return j
    reads = [_Reading(r, (pages or {}).get(r.get("url") or "", "")) for r in rows]
    names = {key_of(w) for w in query_words(query) if is_name(w)}
    j.missing = [w for w in query_words(query)
                 if not _UNSPACED.search(w) and not any(rd.has(key_of(w)) for rd in reads)]

    def split(ks: List[str], nm: set) -> List[bool]:
        hits = [{k for k in ks if rd.has(k)} for rd in reads]
        need = _needed(len(ks))
        # A news search is answered by a paper's front page as well as by an
        # article.
        if is_news_query(query):
            need = max(1, need - 1)
        named = [bool(nm & (h | rd.numbers)) for h, rd in zip(hits, reads)]
        if sum(named) >= 2:
            return named        # the thing itself was found: another make's page is not it
        # A page that was read is about the query when one passage of it is: all
        # of two or three words, most of more, because a page has room for a
        # stray pair. One that never names the thing is not about the thing.
        most = len(ks) if len(ks) <= 3 else max(need, math.ceil(len(ks) * 0.6))
        ok = [n or (rd.about(ks, need, most) and not (nm and not rd.bare) if rd.read else len(h) >= need)
              for n, h, rd in zip(named, hits, reads)]
        # A word every result carries says little about any of them: "plant"
        # and "schedule" for "plant maintenance shutdown schedule". Each word
        # counts by how few carry it, and a page with only the common ones goes
        # when another has the rest.
        if len(ks) >= 3 and not any(named) and not any(rd.read for rd in reads):
            weight = {k: math.log(1 + len(reads) / n) for k in ks if (n := sum(k in h for h in hits))}
            share = [sum(weight[k] for k in h) for h in hits]
            best = max(share, default=0)
            ok = [o and s >= best * _SHARE_OF_BEST for o, s in zip(ok, share)]
        return ok

    on = split(keys, names)
    if also:
        also_keys = _query_keys(also)
        if also_keys:
            on = [a or b for a, b in zip(on, split(also_keys, {key_of(w) for w in query_words(also) if is_name(w)}))]

    # One word, or two, has more than one meaning. What was being talked about
    # says which, when the results themselves differ on it.
    if len(keys) <= 2 and not names and context:
        ctx = _context_keys(context, keys)
        near = [sum(1 for k in ctx if k in rd.keys) for rd in reads]
        some = [any(rd.has(k) for k in keys) for rd in reads]
        said = {key_of(w) for w in words_of(context[-CONTEXT_CHARS:])}
        tied = any(k in said for k in keys)
        best = max((n for n, ok in zip(near, some) if ok), default=0)
        agree = sum(1 for n, ok in zip(near, some) if ok and n >= 2)
        if best >= 2 and (tied or (best >= 3 and agree >= 2)):
            # A page that shares two of the conversation's words is about it,
            # with or without the query's second word.
            on = [(ok and n > 0) or (any_of and n >= 2) for ok, any_of, n in zip(on, some, near)]
        elif tied and best == 0 and len(ctx) >= 3:
            # Nothing that came back has anything to do with the conversation
            # the word was used in: another meaning took the whole page.
            j.poor = True
    every = [*keys, *(_query_keys(also) if also else [])]
    asked = names | {key_of(w) for w in query_words(also) if is_name(w)}
    for r, ok, rd in zip(rows, on, reads):
        # Another thing's name in the title says what the page is about.
        mute = not rd.read and (not any(rd.has(k) for k in every)
                                or bool(asked) and not (rd.titled - asked) and not any(rd.has(k) for k in asked))
        (j.kept if ok else j.unsure if rd.thin else j.silent if mute else j.dropped).append(r)
    if not j.kept or (len(rows) >= 4 and len(j.kept) * 4 <= len(rows)):
        j.poor = True
    return j


# ----------------------------------------------------------------------
# One better query
# ----------------------------------------------------------------------

_SENTENCE = re.compile(r"[.!?;:\n\r|()\[\]{}]+(?=\s|$)|[\n\r|()\[\]{}]")
_POSSESSIVE = re.compile(r"['\u2019]s\b", re.I)


def words_beside(query: str, context: str, limit: int = 2) -> List[str]:
    """The words that stand right next to the query's own words in the
    conversation, the most used first: "GPU" and "rack" for "server".

    Only a direct neighbour, never the sentence: a neighbour is part of the
    name of the thing, and the rest of the sentence is what the person said
    about it. A possessive ("Dana's server") is somebody, not a kind."""
    from src.memory_retrieval import STOPWORDS
    keys = set(_query_keys(query))
    found: Counter = Counter()
    first: Dict[str, str] = {}
    for sentence in _SENTENCE.split((context or "")[-CONTEXT_CHARS:]):
        owners = {m.group(0) for m in re.finditer(r"\w+(?=['\u2019]s\b)", sentence)}
        ws = words_of(_POSSESSIVE.sub(" ", sentence))
        for i, w in enumerate(ws):
            if key_of(w) not in keys:
                continue
            for near in (i - 1, i + 1):
                if not 0 <= near < len(ws):
                    continue
                n = ws[near]
                k = key_of(n)
                if (k in keys or len(n) < 3 or n in owners or _weak(n) or is_name(n)
                        or n.lower() in STOPWORDS or n.lower() in _FILLER_TERMS
                        or n.lower() in FRESH_TERMS):
                    continue
                # What comes before a noun says its kind.
                found[k] += 3 if near < i else 2
                first.setdefault(k, n)
    return [first[k] for k, _n in found.most_common(limit)]


def sharpen(query: str, found: Judgement, context: str = "") -> Optional[str]:
    """A query worth asking once more after ``found``, or None.

    Never OR terms and never a word the person's question or conversation did
    not hold (`query.enhance_query` says what that did)."""
    ws = query_words(query)
    if not ws:
        return None
    operators = " ".join(m.group(0) for m in _OPERATOR.finditer(query or ""))
    if len(_query_keys(query)) <= 2 and not any(is_name(w) for w in ws):
        beside = words_beside(query, context)
        if beside:
            return " ".join([*beside, *ws, operators]).strip()
    if len(ws) < 2:
        return None
    missing = {key_of(w) for w in found.missing}
    # Words written together with capitals ("Old School RuneScape") are one
    # name and move as one.
    parts: List[List[str]] = []
    for i, w in enumerate(ws):
        if i and w[0].isupper() and ws[i - 1][0].isupper() and not is_name(w) and not is_name(ws[i - 1]):
            parts[-1].append(w)
        else:
            parts.append([w])
    parts.sort(key=lambda p: (not any(is_name(w) for w in p), not any(key_of(w) in missing for w in p)))
    ordered = [w for p in parts for w in p]
    if ordered == ws and len(ws) <= 7:
        return None
    return " ".join([*ordered[:7], operators]).strip()


def loosen(query: str) -> Optional[str]:
    """A search that found nothing, asked less narrowly: no operators, and a
    model or part number by itself or with the last word, else the first four
    words. None when that takes nothing out."""
    ws = query_words(query)
    names = [w for w in ws if is_name(w)]
    if names:
        rest = [w for w in ws if w not in names]
        kept = [names[0], *rest[-1:]] if len(ws) > 3 else names[:1]
    else:
        kept = ws[:4]
    out = " ".join(kept)
    if not out or len(kept) == len(words_of(query or "")):
        return None
    return out


def named_things(question: str, limit: int = 2) -> List[str]:
    """The model and part numbers in ``question``, each with the word or two
    the person wrote beside it ("G292-Z20 GPU server"), for a search made in
    their own words before a model adds what it guesses the thing is."""
    out, seen = [], set()
    for sentence in _SENTENCE.split(question or ""):
        for clause in re.split(r",", sentence):
            ws = words_of(clause)
            for i, w in enumerate(ws):
                before = [ws[i - 1]] if i and _says(ws[i - 1]) and ws[i - 1][0].isupper() else []
                # "RTX 5090": a number beside a capitalised word is a name too.
                numbered = bool(before) and w.isdigit() and not _weak(w)
                # A kind with one digit ("DDR4", "Gen4") names no one thing.
                named = is_name(w) and (sum(c.isdigit() for c in w) >= 2 or len(w) >= 6)
                if not (named or numbered) or key_of(w) in seen:
                    continue
                seen.add(key_of(w))
                after = []
                for n in ws[i + 1:i + 3]:
                    if not _says(n):
                        break
                    after.append(n)
                out.append(" ".join([*before, w, *after]))
    # The one with both letters and digits mixed the most is the rarest name.
    out.sort(key=lambda t: -max([len(w) for w in t.split() if is_name(w)] or [0]))
    return out[:limit]


def drop_guesses(query: str, known: str) -> str:
    """``query`` without a make or model nobody named.

    Asked about "G292-Z20", a small model wrote "HPE ProLiant DL380 Gen10
    G292-Z20 site:hpe.com": every search then looked for another company's
    server, on a site that has never heard of this one. A model number that
    ``known`` (the question and what has been read so far) does not hold goes,
    with the capitalised words written round it, and so does a ``site:`` whose
    name is not in it. "" when nothing but a guess was there."""
    have = set(keys_of(known))
    low = (known or "").lower()

    def site(m):
        op, _, value = m.group(0).partition(":")
        if op.lstrip("-").lower() != "site":
            return m.group(0)
        host = value.strip().lower().split("/")[0]
        host = host[4:] if host.startswith("www.") else host
        return m.group(0) if host and (host in low or key_of(host.split(".")[0]) in have) else " "

    text = _OPERATOR.sub(site, query or "")
    toks = text.split()

    def unseen(t: str) -> bool:
        ws = words_of(t)
        return bool(ws) and all(key_of(w) not in have for w in ws)

    def bare(t: str) -> str:
        return t.strip(".,;:!?()[]\"'")

    gone = {i for i, t in enumerate(toks) if not _OPERATOR.fullmatch(t) and is_name(bare(t))
            and sum(c.isdigit() for c in t) >= 2 and unseen(t)}
    if gone:
        for i in sorted(gone):
            for step in (-1, 1):
                j = i + step
                while 0 <= j < len(toks) and j not in gone and bare(toks[j])[:1].isupper() and unseen(toks[j]):
                    gone.add(j)
                    j += step
        toks = [t for i, t in enumerate(toks) if i not in gone]
    out = " ".join(toks)
    return out if query_words(out) else ""


def _says(word: str) -> bool:
    from src.memory_retrieval import STOPWORDS
    return (len(word) > 1 and word.lower() not in STOPWORDS
            and word.lower() not in _FILLER_TERMS and not _weak(word))


# ----------------------------------------------------------------------
# What must not leave
# ----------------------------------------------------------------------

_PRIVATE = (
    re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s/@]*@\S+", re.I),                       # a login in an address
    re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b"),                                # an email address
    re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?::\d+|/\d{1,2})?(?![\w.])"),    # an IPv4 address
    re.compile(r"\b(?:[0-9a-f]{1,4}:){4,7}[0-9a-f]{0,4}\b", re.I),                  # an IPv6 address
    re.compile(r"\b(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}\b", re.I),                     # a MAC address
    re.compile(r"[A-Z]:\\+Users\\+\S+|/(?:home|Users)/\S+", re.I),                  # a home folder
    re.compile(r"\b(?:sk|pk|ghp|gho|ghu|ghs|ghr|xox[abps]|hf|glpat)[-_][\w-]{8,}\b"),
    re.compile(r"\b(?=[\w-]*\d)(?=[\w-]*[A-Za-z])[A-Za-z0-9_-]{32,}\b"),            # a key, a session id
    re.compile(r"\b[\w-]+(?:\.[\w-]+)*\.(?:local|lan|home|internal|corp|localdomain|home\.arpa)\b", re.I),
    re.compile(r"(?<![\w+])\+\d[\d ().-]{7,}\d(?!\w)|(?<![\w-])\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}(?!\w)"),  # a phone number
    re.compile(r"(?<![\w-])(?:\d[ -]?){12,}\d(?!\w)"),                                  # a card or account number
)


def keep_private(query: str, typed: str = "", names: Iterable[str] = ()) -> str:
    """``query`` without what must not go to an outside engine.

    ``typed``: this message, the person's own words; what is in it stays.
    ``names``: what the person called their own machines and services. A name
    that is an ordinary word they did not type ("router") is a word and stays;
    one that carries a digit, a dash or a dot ("mse-1") names a machine."""
    out = str(query or "")
    said = (typed or "").lower()

    def cut(m):
        return m.group(0) if m.group(0).lower() in said else " "

    for pat in _PRIVATE:
        out = pat.sub(cut, out)
    for name in names or ():
        n = str(name or "").strip()
        if len(n) < 3 or n.lower() in said or not re.search(r"[\d._-]", n):
            continue
        out = re.sub(rf"(?<!\w){re.escape(n)}(?!\w)", " ", out, flags=re.I)
    return " ".join(out.split())


def private_names(owner: Optional[str]) -> List[str]:
    """What this person called the machines and services on their own map."""
    if not owner:
        return []
    try:
        from src import infra
        return [str(row.get("name") or "") for row in infra.names(owner)]
    except Exception as e:  # noqa: BLE001 — a map unread has no names to hold back
        logger.warning("search: the names on the person's map were not read: %s", e)
        return []


def left_out_line(dropped: Sequence[Dict], limit: int = 4) -> str:
    """What was left out, by title, so a wrong call here can be seen."""
    titles = [str(r.get("title") or r.get("url") or "").strip()[:70] for r in dropped]
    titles = [t for t in titles if t]
    if not titles:
        return ""
    n = len(dropped)
    more = f" and {n - limit} more" if n > limit else ""
    return (f"Left out {n} result{'' if n == 1 else 's'} about something else: "
            + "; ".join(titles[:limit]) + more + ".")


def unread_line(rows: Sequence[Dict], limit: int = 3) -> str:
    """What came back, says too little to tell, and was not read: named with
    its address, so a reader who wants it can open it."""
    said = [f"{str(r.get('title') or '').strip()[:70]} ({r['url']})" for r in rows if r.get("url")]
    if not said:
        return ""
    n = len(said)
    more = f" and {n - limit} more" if n > limit else ""
    return (f"Not read and not listed, {n} result{'' if n == 1 else 's'} whose title and summary do not say "
            f"whether {'it is' if n == 1 else 'they are'} about this: " + "; ".join(said[:limit]) + more + ".")
