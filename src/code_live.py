# SPDX-License-Identifier: AGPL-3.0-or-later
"""Live editing together: people and agents in one file (`code-ide` P13, `B2333`).

**One live document per open file.** While anyone has a file open in the Code
window, Pantheon holds its text here, in memory, keyed by the workstation
account and the file's path. Every editor of that file, in any tab, browser or
person, edits the same document; nothing locks. The editors speak
`@codemirror/collab`'s protocol (CodeMirror's own, MIT): each sends its changes
with the version it built them on, this module takes them only at the current
version (an editor that is behind pulls what it missed, rebases its own
changes over them, and sends again), and every editor pulls the changes it has
not seen. So edits merge character by character and every editor converges on
the same text. An editor's undo undoes its own edits only (CodeMirror's history
never records a change that came from elsewhere).

**Disk is written from the document**, a moment after the last change
(`FLUSH_DELAY_S`), or at once when someone saves; a file nobody has open is
written as before.

**Agents edit the document too.** Before an agent's tool runs in a workstation
(`run_in_workstation`), the account's live documents are written out and held,
so the agent reads what the people see; after it, each file it wrote is merged
into its document three ways (what was on disk before the tool, what the
people have typed since, what the agent wrote), so a person typing elsewhere in
the file keeps every keystroke and sees the agent's change land where it was
made. The change is attributed to the agent, and its cursor shows there for a
while.

**Outside changes.** A change made on disk by anything else (a terminal, `git
checkout`, an outside agent) is noticed while the document is open (it is read
again every `DISK_CHECK_S`) and merged in the same way, attributed to "your
workstation". It never replaces what the people typed.

**Who may join.** A document belongs to one workstation account. Only a person
whose workstation is that account (their own, or a shared VM an admin gave
them, the 2026-11-17 ruling) reaches it; `workstation_for` decides, as it
decides every Code route. A document id is never accepted from a caller: the
account comes from who is asking.

**A shared project is one room** (`B2565`). A file in a Code project shared
with people (`src/code_projects.py`) is keyed by the project, `project:<id>`,
never by whoever opened it, so its owner and every editor meet in one
document, and it is read and written through the owner's account (a share
taken back mid-edit leaves the document working). A viewer joins and pulls
and changes nothing; the routes refuse its push and save. An agent's tool
holds and merges the documents of every shared project its account edits.

**Several copies of Pantheon** (`B2569`). On a deployment of more than one
copy, the live documents are kept by one of them, the copy that holds the
duties lease (`src/leader.py`): every editor's join, push, pull, save and leave
is passed to it (`src/leader_forward.py`), so there is still one document per
file and nothing to reconcile. Two things happen on the other copies and
reach it over the line between copies (`src/bus.py`, topic `live`): an
agent's tool, whose documents that copy is asked to write out and hold before
the tool runs and to merge after (`FarAgentTurn`), and the people strip of a
Code project, which the copy keeping the documents says every
`ROSTER_EVERY` seconds and whenever someone opens or closes a file.

Positions on the wire are CodeMirror's: UTF-16 code units, with lines joined by
"\\n" (the editor's own save writes "\\n" too). Text here is a Python string.
"""
from __future__ import annotations

import asyncio
import contextlib
import difflib
import hashlib
import logging
import re
import time
import uuid
from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import dataclass, field
from itertools import accumulate
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

#: The largest file edited live, in bytes; a bigger one opens as before.
LIVE_MAX_BYTES = 2_000_000
#: How long after the last change the document is written to disk.
FLUSH_DELAY_S = 0.6
#: How often an open document's file is read again for outside changes.
DISK_CHECK_S = 1.5
#: The longest a pull waits for something new.
PULL_WAIT_MAX_S = 25.0
#: Changes kept for an editor that is behind; one further behind starts over.
LOG_MAX = 4000
#: An editor that has not pulled for this long has left.
PEER_GONE_S = 45.0
#: How long an agent's cursor stays where it last wrote.
AGENT_SHOWN_S = 20.0
#: The most people and agents shown in one document.
PEERS_MAX = 32
#: Updates one push may carry.
PUSH_MAX = 200

#: The name an outside change is attributed to.
WORKSTATION = "your workstation"

_PALETTE = 8   # colours the editor draws; a peer gets one by the order it joined


class LiveError(Exception):
    """A request the live document refuses; `status` is the HTTP answer."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


# ── positions: UTF-16 on the wire, code points here ──────────────────────────

def _u16_len(s: str) -> int:
    if s.isascii():
        return len(s)
    return len(s.encode("utf-16-le")) // 2


def _cp_after(text: str, pos: int, u16: int) -> int:
    """The code-point index `u16` UTF-16 units after index `pos` in `text`. It
    reads only that stretch, so a change set is one pass over the text."""
    stretch = text[pos:pos + u16]
    if stretch.isascii() or max(stretch) <= "\uffff":
        return min(pos + u16, len(text))
    n = 0
    for i, ch in enumerate(stretch, pos):
        if n >= u16:
            return i
        n += 2 if ord(ch) > 0xFFFF else 1
    return pos + len(stretch)


def apply_json(text: str, changes: Any) -> Tuple[str, List[Tuple[int, int, str]]]:
    """Apply a CodeMirror `ChangeSet.toJSON()` to `text`: the new text and the
    edits as `(from, to, insert)` in `text`'s code points. Refuses a change set
    that doesn't cover the text exactly (it was built on another version)."""
    if not isinstance(changes, list):
        raise LiveError(400, "“changes” is a change set.")
    total = 0
    for part in changes:
        if isinstance(part, int) and part >= 0:
            total += part
        elif (isinstance(part, list) and part and isinstance(part[0], int) and part[0] >= 0
              and all(isinstance(x, str) for x in part[1:])):
            total += part[0]
        else:
            raise LiveError(400, "A change set is made of lengths and replacements.")
    if total != _u16_len(text):
        raise LiveError(409, "That change was made on another version of the file.")
    out: List[str] = []
    edits: List[Tuple[int, int, str]] = []
    pos = 0
    for part in changes:
        n = part if isinstance(part, int) else part[0]
        end = _cp_after(text, pos, n)
        if isinstance(part, int):
            out.append(text[pos:end])
        else:
            ins = "\n".join(part[1:]) if len(part) > 1 else ""
            out.append(ins)
            edits.append((pos, end, ins))
        pos = end
    return "".join(out), edits


def to_json(text: str, edits: Sequence[Tuple[int, int, str]]) -> List[Any]:
    """`edits` on `text` (sorted, apart, code points) as a CodeMirror change set."""
    parts: List[Any] = []
    pos = 0
    for a, b, ins in edits:
        if a > pos:
            parts.append(_u16_len(text[pos:a]))
        part: List[Any] = [_u16_len(text[a:b])]
        if ins:
            part.extend(ins.split("\n"))
        parts.append(part)
        pos = b
    if pos < len(text) or not parts:
        parts.append(_u16_len(text[pos:]))
    return parts


def apply_edits(text: str, edits: Sequence[Tuple[int, int, str]]) -> str:
    out: List[str] = []
    pos = 0
    for a, b, ins in edits:
        out.append(text[pos:a])
        out.append(ins)
        pos = b
    out.append(text[pos:])
    return "".join(out)


# ── diff and the three-way merge ─────────────────────────────────────────────

_TOKEN = re.compile(r"\w+|\s+|[^\w\s]", re.UNICODE)
#: Pairs looked at one by one without more ado (1,000 lines by 1,000). What is
#: bigger is first cut where a line is in both texts once: `difflib` alone takes
#: minutes over a long file whose lines are much alike, and everybody waits.
PAIRS_MAX = 1_000_000
#: The steps one whole diff may take, a fraction of a second. What is not told
#: apart by then counts as changed: a bigger edit, and still the right text.
STEPS_MAX = 3_000_000
#: What looking at one more stretch costs before anything in it is compared.
_STRETCH_STEPS = 50


def _changed_runs(a: List[str], b: List[str], left: List[int]) -> List[Tuple[int, int, int, int]]:
    """Where `b` differs from `a`: `(i1, i2, j1, j2)` runs, in order. `left`
    holds the steps the diff may still take."""
    out: List[Tuple[int, int, int, int]] = []
    todo = [(0, len(a), 0, len(b))]         # taken from the end, so the first is last
    while todo:
        i1, i2, j1, j2 = todo.pop()
        if i1 == i2 or j1 == j2 or left[0] <= 0:
            if i1 < i2 or j1 < j2:
                out.append((i1, i2, j1, j2))
            continue
        if (i2 - i1) * (j2 - j1) <= PAIRS_MAX:
            runs = _compared(a, i1, i2, b, j1, j2, left)
            if runs is not None:
                out += runs
                continue
        while i1 < i2 and j1 < j2 and a[i1] == b[j1]:
            i1, j1 = i1 + 1, j1 + 1
        while i1 < i2 and j1 < j2 and a[i2 - 1] == b[j2 - 1]:
            i2, j2 = i2 - 1, j2 - 1
        size = (i2 - i1) + (j2 - j1)
        left[0] -= 2 * size
        anchors = _once_in_both(a, i1, i2, b, j1, j2) if left[0] > 0 else []
        if not anchors:
            runs = _compared(a, i1, i2, b, j1, j2, left)
            out += [(i1, i2, j1, j2)] if runs is None and size else runs or []
            continue
        parts, x, y = [], i1, j1
        for i, j in anchors:
            if x < i or y < j:
                parts.append((x, i, y, j))
            x, y = i + 1, j + 1
        if x < i2 or y < j2:
            parts.append((x, i2, y, j2))
        todo += reversed(parts)
    return out


def _compared(a: List[str], i1: int, i2: int, b: List[str], j1: int, j2: int,
              left: List[int]) -> Optional[List[Tuple[int, int, int, int]]]:
    """The changed runs of one stretch as `difflib` finds them, or None when
    one look at it takes more than is `left`. Its longest match is looked for, then the
    longest on each side of that, for as long as there are steps."""
    left[0] -= _STRETCH_STEPS + (i2 - i1) + (j2 - j1)
    if left[0] <= 0:
        return None
    sm = difflib.SequenceMatcher(None, a[i1:i2], b[j1:j2], autojunk=False)
    # What the search looks at, up to each piece: every equal piece of the other.
    looks = [0, *accumulate(1 + len(sm.b2j.get(x, ())) for x in sm.a)]
    if looks[-1] > left[0]:
        return None
    same: List[Tuple[int, int, int]] = [(i2 - i1, j2 - j1, 0)]
    todo = [(0, i2 - i1, 0, j2 - j1)]
    while todo:
        x1, x2, y1, y2 = todo.pop()
        steps = looks[x2] - looks[x1]
        if steps > left[0]:
            continue
        left[0] -= steps
        x, y, n = sm.find_longest_match(x1, x2, y1, y2)
        if n:
            same.append((x, y, n))
            if x1 < x and y1 < y:
                todo.append((x1, x, y1, y))
            if x + n < x2 and y + n < y2:
                todo.append((x + n, x2, y + n, y2))
    out: List[Tuple[int, int, int, int]] = []
    x = y = 0
    for at, to, n in sorted(same):
        if x < at or y < to:
            out.append((i1 + x, i1 + at, j1 + y, j1 + to))
        x, y = at + n, to + n
    return out


def _once_in_both(a: List[str], i1: int, i2: int, b: List[str], j1: int, j2: int) -> List[Tuple[int, int]]:
    """The longest run of `(i, j)`, both rising, of pieces that are in each
    stretch exactly once."""
    in_a, in_b = Counter(a[i1:i2]), Counter(b[j1:j2])
    where = {b[j]: j for j in range(j1, j2) if in_b[b[j]] == 1}
    pairs = [(i, where[a[i]]) for i in range(i1, i2) if in_a[a[i]] == 1 and a[i] in where]
    ends: List[int] = []            # the lowest j a run of each length ends at
    at: List[int] = []              # which pair that is
    before: List[int] = []
    for n, (_, j) in enumerate(pairs):
        k = bisect_left(ends, j)
        before.append(at[k - 1] if k else -1)
        if k == len(ends):
            ends.append(j)
            at.append(n)
        else:
            ends[k], at[k] = j, n
    out: List[Tuple[int, int]] = []
    n = at[-1] if at else -1
    while n >= 0:
        out.append(pairs[n])
        n = before[n]
    return out[::-1]


def diff(a: str, b: str) -> List[Tuple[int, int, str]]:
    """The edits that make `a` into `b`: lines first, then the characters of
    each changed run of lines, so an edit is as small as what changed."""
    if a == b:
        return []
    left = [STEPS_MAX]
    la = a.splitlines(keepends=True)
    lb = b.splitlines(keepends=True)
    starts = [0]
    for line in la:
        starts.append(starts[-1] + len(line))
    edits: List[Tuple[int, int, str]] = []
    for i1, i2, j1, j2 in _changed_runs(la, lb, left):
        old = "".join(la[i1:i2])
        new = "".join(lb[j1:j2])
        at = starts[i1]
        if old and new and len(old) + len(new) <= 40_000 and left[0] > 0:
            # Words, runs of spaces and single marks: an edit ends where a
            # word does, not inside one that merely shares letters.
            ta, tb = _TOKEN.findall(old), _TOKEN.findall(new)
            offs = [0]
            for tok in ta:
                offs.append(offs[-1] + len(tok))
            for x1, x2, y1, y2 in _changed_runs(ta, tb, left):
                edits.append((at + offs[x1], at + offs[x2], "".join(tb[y1:y2])))
        else:
            edits.append((at, at + len(old), new))
    return _tidy(edits)


def _tidy(edits: Iterable[Tuple[int, int, str]]) -> List[Tuple[int, int, str]]:
    """Sorted, with touching edits joined and empty ones dropped."""
    out: List[Tuple[int, int, str]] = []
    for a, b, ins in sorted(edits, key=lambda e: (e[0], e[1])):
        if a == b and not ins:
            continue
        if out and out[-1][1] == a:
            pa, _pb, pins = out[-1]
            out[-1] = (pa, b, pins + ins)
        else:
            out.append((a, b, ins))
    return out


class _Moved:
    """Where a place in a text is after `edits` (apart and in order)."""

    def __init__(self, edits: Sequence[Tuple[int, int, str]], *, wire: bool = False):
        self.edits = edits
        self.length = _u16_len if wire else len
        self.starts = [a for a, _b, _ in edits]
        self.ends = [b for _a, b, _ in edits]
        self.by = [0, *accumulate(self.length(ins) - (b - a) for a, b, ins in edits)]

    def at(self, p: int, after: bool) -> int:
        """`p` in the text the edits made. `after`: past an insertion made
        exactly there (theirs lands after ours)."""
        k = bisect_left(self.ends, p)
        if k < len(self.edits) and self.ends[k] == p and (self.starts[k] < p or after):
            k += 1
        if k < len(self.edits) and self.starts[k] < p < self.ends[k]:
            return self.starts[k] + self.by[k] + (self.length(self.edits[k][2]) if after else 0)
        return p + self.by[k]

    def cuts(self, f: int, t: int) -> List[int]:
        """`f`, `t`, and where an edit begins or ends between them, in order."""
        inside = {x for a, b, _ in self.edits[bisect_right(self.ends, f):bisect_left(self.starts, t)]
                  for x in (a, b) if f < x < t}
        return sorted({f, t} | inside)

    def changed(self, x: int, y: int) -> bool:
        """One edit replaced all of `x` to `y`."""
        k = bisect_right(self.starts, x) - 1
        return k >= 0 and self.starts[k] < self.ends[k] and y <= self.ends[k]


def merge3(base: str, ours: str, theirs: str) -> List[Tuple[int, int, str]]:
    """The edits that bring `theirs`' changes to `base` into `ours`, keeping
    every change `ours` made: what both deleted is gone once; text `ours`
    wrote inside a span `theirs` replaced stays, and theirs lands after it."""
    local = diff(base, ours)
    mine = _Moved(local)
    same = set(local)
    out: List[Tuple[int, int, str]] = []
    for f, t, ins in diff(base, theirs):
        if (f, t, ins) in same:
            continue   # made on both sides already, including a shared insertion
        # The base text theirs removed that ours left alone, piece by piece.
        cuts = mine.cuts(f, t)
        for x, y in zip(cuts, cuts[1:]):
            if mine.changed(x, y):
                continue   # ours changed this piece already
            out.append((mine.at(x, True), mine.at(y, False), ""))
        if ins:
            at = mine.at(t, True)
            out.append((at, at, ins))
    return _tidy(out)


# ── the documents ────────────────────────────────────────────────────────────

def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass
class Peer:
    client_id: str
    who: str           # the person's user name, or "agent:<id>", or the workstation
    name: str          # what the editor shows
    kind: str          # "person", "agent" or "workstation"
    color: int
    sel: Optional[Dict[str, int]] = None   # {"anchor", "head", "version"}
    seen: float = field(default_factory=time.monotonic)
    autosave: bool = True   # `B2443`: this person's editor writes on its own after typing
    typed: int = -1       # revision of last edit, not a cursor motion
    viewer: bool = False    # reads along in a shared project, and never writes

    def public(self) -> Dict[str, Any]:
        return {"id": self.client_id, "name": self.name, "kind": self.kind,
                "color": self.color, "sel": self.sel, "typed": self.typed, "viewer": self.viewer}



# Review belongs to the live document. Only an authenticated editor in that
# document can decide, and only against the version they actually reviewed.
# The bounded previews on the pull channel never contain another file.
@dataclass
class _Target:
    """One overlap, with a separate line number for each source snapshot."""
    base_at: int
    base_line: int
    incoming_line: int
    at: int      # code-point offset in the current shared text
    line: int    # current shared line, shown beside the live editor

    def line_in(self, base: str, text: str) -> int:
        if base == text:
            return self.base_line
        at = _Moved(diff(base, text)).at(self.base_at, True)
        return text.count("\n", 0, at) + 1


@dataclass
class _Proposal:
    id: str
    name: str
    key: str
    base: str
    version: Optional[int]
    incoming: str
    target: _Target
    author: str = ""
    ready: Optional[int] = None
    candidate: Optional[str] = None
    sample: str = field(init=False)
    prepared_sample: str = ""
    prepared_line: Optional[int] = None

    def __post_init__(self) -> None:
        self.sample = _sample(self.incoming, self.target.incoming_line)

    def summary(self, version: int) -> Dict[str, Any]:
        prepared = self.ready == version and self.candidate is not None
        return {"id": self.id, "name": self.name, "line": self.target.line,
                "base": self.version, "editor": self.author,
                "ready": prepared, "preview": self.prepared_sample if prepared else self.sample}


def _sample(text: str, number: int) -> str:
    """A short line for the in-editor hint. Review always has the full text."""
    start = 0
    for _ in range(max(0, number - 1)):
        start = text.find("\n", start) + 1
        if start == 0:
            return ""
    return text[start:start + 200].partition("\n")[0]


def _touches(text: str, edits: Sequence[Tuple[int, int, str]]) -> List[Tuple[int, int]]:
    """Intervals of source lines. Adding whole lines *before* a line doesn't
    change it, but two writers inserting at the same boundary do overlap."""
    out = []
    for a, b, ins in edits:
        start = text.rfind("\n", 0, a) + 1
        if a == b == start and ins.endswith("\n"):
            out.append((2 * a - 1, 2 * a - 1))
            continue
        end = text.find("\n", max(a, b - 1))
        out.append((2 * start, 2 * (len(text) if end < 0 else end)))
    return out


def _overlap(base: str, shared: str, proposed: str) -> Optional[_Target]:
    if base == shared or base == proposed or shared == proposed:
        return None
    # A tool can read an intervening save. Identical changes already
    # present on both sides are neither competing edits nor new input.
    local, remote = diff(base, shared), diff(base, proposed)
    common = set(local).intersection(remote)
    mine = _touches(base, [edit for edit in local if edit not in common])
    index = 0
    for left, right in _touches(base, [edit for edit in remote if edit not in common]):
        while index < len(mine) and mine[index][1] < left:
            index += 1
        if index < len(mine) and mine[index][0] <= right:
            pos = (max(left, mine[index][0]) + 1) // 2
            at = _Moved(local).at(pos, True)
            proposed_at = _Moved(remote).at(pos, True)
            return _Target(pos, base.count("\n", 0, pos) + 1, proposed.count("\n", 0, proposed_at) + 1,
                           at, shared.count("\n", 0, at) + 1)
    return None


def _combine(base: str, shared: str, proposed: str) -> Optional[str]:
    """Only combine disjoint spans. In particular two replacements of one
    token must not be concatenated or applied in winner-takes-all order."""
    edits = sorted(set(diff(base, shared) + diff(base, proposed)))
    for (a, b, _), (c, d, _) in zip(edits, edits[1:]):
        if c < b or (a == b == c == d):
            return None
    return apply_edits(base, edits)


class LiveDoc:
    """One file's live text, shared by everyone editing it."""

    def __init__(self, account: str, path: str, client, text: str, room: Optional[str] = None):
        self.account = account
        self.room = room or account           # `B2565`: `project:<id>` for a shared project
        self.path = path
        self.client = client
        self.text = text
        self.version = 0
        self.log: List[Dict[str, Any]] = []   # the changes since `log_start`
        self.log_start = 0
        self.disk_version: Optional[int] = 0
        self.sequence = 0
        self.drafts: Dict[str, Dict[str, Any]] = {}
        self.exit_after_tool: Optional[Tuple[bool, str]] = None
        self.quarantined: Optional[str] = None  # restore the saved copy before any normal disk merge
        self.proposals: Dict[str, _Proposal] = {}
        self.messages: List[Dict[str, Any]] = []
        self.disk_text = text                 # what the file holds, as far as this knows
        self.disk_sha = _sha(text)
        self.eol = "\n"                       # `B2442`: the line ending the file is written with
        self.peers: Dict[str, Peer] = {}
        self._colors = 0
        self.hold = 0                         # agents at work: no flush, no disk check
        self.last_check = time.monotonic()
        self.dirty_at: Optional[float] = None
        self.gone = False
        self.let_go = False   # `B2573`: Don't save; no kept copy outlives it
        #: Who typed what the file does not hold yet; "" for text that came back
        #: from a kept copy. Each lets go of their own only.
        self.unsaved_by: set = set()
        self.fresh = True     # nobody is in it yet: what was kept of it comes back first
        self._lock: Optional[asyncio.Lock] = None
        self._event: Optional[asyncio.Event] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._flush_task: Optional[asyncio.Task] = None
        self._keep_task: Optional[asyncio.Task] = None   # `B2573`: hot exit
        self.keep_at = 0.0
        self.restored: Optional[Dict[str, Any]] = None    # `B2573`: what came back

    # Loop-bound objects are made on the loop that uses them.
    def _bind(self) -> None:
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            self._loop = loop
            self._lock = asyncio.Lock()
            self._event = asyncio.Event()
            self._flush_task = None
            self._keep_task = None

    @property
    def lock(self) -> asyncio.Lock:
        self._bind()
        assert self._lock is not None
        return self._lock

    def _bump(self) -> None:
        self._bind()
        assert self._event is not None
        self._event.set()
        self._event = asyncio.Event()

    def saved_revision(self) -> Optional[int]:
        return self.disk_version if self.unsaved() else self.version

    def activity(self) -> Dict[str, Any]:
        return {"saved": self.saved_revision(),
                "proposals": [p.summary(self.version) for p in self.proposals.values()],
                "drafts": list(self.drafts.values()), "messages": list(self.messages)}

    def publish(self) -> None:
        self.sequence += 1
        self._bump()

    def hold_proposal(self, p: _Proposal) -> None:
        # A repeated tool attempt must not replace a teammate's open review.
        if any(q.key == p.key and q.incoming == p.incoming for q in self.proposals.values()):
            return
        if len(self.proposals) >= 4:
            raise LiveError(409, "Resolve an existing proposal before adding another.")
        self.proposals[p.id] = p
        self.publish()

    def agent_change(self, edits, client_id: str, who: str, name: str, kind: str) -> None:
        self._take(edits, client_id, who)
        peer = self.peers.get(client_id)
        if peer is None:
            peer = self.peers[client_id] = Peer(client_id, who, name, kind, self.color_for())
        peer.seen = time.monotonic()
        peer.typed = self.version
        last = edits[-1]
        at = _u16_len(self.text[: _Moved(edits).at(last[1], True)])
        peer.sel = {"anchor": at, "head": at, "version": self.version}
        self._bump()
        _keep_soon(self)

    def map_targets(self, edits: List[Tuple[int, int, str]]) -> None:
        # A teammate can add a header or remove a line while review is
        # pending. Keep the editor hint and the comparison on the same text.
        if not self.proposals or not edits:
            return
        moved = _Moved(edits)
        for proposal in self.proposals.values():
            target = proposal.target
            target.at = moved.at(target.at, True)
            line = self.text.count("\n", 0, target.at) + 1
            if line != target.line:
                target.line = line
                self.sequence += 1

    def map_peers(self, changes: List[Any]) -> None:
        """The wire and the cursors both use UTF-16. Move an idle person's
        selection through the new edit so later presence polls can't undo it."""
        if not any(p.sel for p in self.peers.values()):
            return
        pos = 0
        spans = []
        for part in changes:
            if isinstance(part, int):
                pos += part
            else:
                spans.append((pos, pos + part[0], "\n".join(part[1:])))
                pos += part[0]
        moved = _Moved(spans, wire=True)
        for p in self.peers.values():
            if p.sel:
                p.sel = {"anchor": moved.at(p.sel["anchor"], False),
                         "head": moved.at(p.sel["head"], False), "version": self.version + 1}

    def color_for(self) -> int:
        c = self._colors % _PALETTE
        self._colors += 1
        return c

    def peer_list(self, me: str = "") -> List[Dict[str, Any]]:
        now = time.monotonic()
        out = []
        for p in self.peers.values():
            if p.client_id == me:
                continue
            if p.kind == "person" and now - p.seen > PEER_GONE_S:
                continue
            if p.kind != "person" and now - p.seen > AGENT_SHOWN_S:
                continue
            info = p.public()
            if me in self.peers and p.kind == "person" and self.peers[me].who == p.who:
                info["same_user"] = True
            out.append(info)
        return out

    def _forget_old(self) -> None:
        now = time.monotonic()
        for cid, p in list(self.peers.items()):
            limit = PEER_GONE_S if p.kind == "person" else AGENT_SHOWN_S
            if now - p.seen > limit * 2:
                del self.peers[cid]

    def autosaves(self) -> bool:
        """`B2443`: someone in the file has autosave after typing on."""
        now = time.monotonic()
        return any(p.kind == "person" and p.autosave and now - p.seen <= PEER_GONE_S
                   for p in self.peers.values())

    def unsaved(self) -> bool:
        """`B2443`: the text differs from what the file holds."""
        return self.text != self.disk_text

    def people(self) -> int:
        now = time.monotonic()
        return sum(1 for p in self.peers.values()
                   if p.kind == "person" and now - p.seen <= PEER_GONE_S)

    def editors(self) -> int:
        """The people in it who may change the file."""
        now = time.monotonic()
        return sum(1 for p in self.peers.values()
                   if p.kind == "person" and not p.viewer and now - p.seen <= PEER_GONE_S)

    # ── changes ──

    def _take(self, edits: List[Tuple[int, int, str]], client_id: str, who: str) -> Dict[str, Any]:
        """Apply `edits` (on the current text) as one change by `client_id`."""
        changes = to_json(self.text, edits)
        self.text = apply_edits(self.text, edits)
        self.map_targets(edits)
        entry = {"changes": changes, "clientID": client_id, "who": who}
        self.map_peers(changes)
        self.log.append(entry)
        self.version += 1
        if len(self.log) > LOG_MAX:
            drop = len(self.log) - LOG_MAX
            self.log = self.log[drop:]
            self.log_start += drop
        self.dirty_at = time.monotonic()
        return entry

    def since(self, version: int) -> Optional[List[Dict[str, Any]]]:
        """The changes after `version`, or None when they are no longer kept."""
        if version < self.log_start or version > self.version:
            return None
        return self.log[version - self.log_start:]

    def push(self, version: int, updates: List[Dict[str, Any]], peer: Peer) -> bool:
        """An editor's changes, built on `version`; False when it is behind."""
        if version != self.version:
            return False
        text = self.text
        staged: List[Tuple[List[Any], List[Tuple[int, int, str]], str]] = []
        for u in updates:
            if not isinstance(u, dict) or u.get("clientID") != peer.client_id:
                raise LiveError(400, "Each change names the editor that made it.")
            text_after, edits = apply_json(text, u.get("changes"))
            staged.append((u.get("changes"), edits, text))
            text = text_after
        if len(text.encode("utf-8")) > LIVE_MAX_BYTES:
            raise LiveError(413, f"A file edited live holds up to {LIVE_MAX_BYTES:,} bytes.")
        for changes, edits, before in staged:
            self.text = apply_edits(before, edits)
            self.map_targets(edits)
            self.map_peers(changes)
            self.log.append({"changes": changes, "clientID": peer.client_id, "who": peer.who})
            self.version += 1
        if len(self.log) > LOG_MAX:
            drop = len(self.log) - LOG_MAX
            self.log = self.log[drop:]
            self.log_start += drop
        if staged:
            peer.typed = self.version
            self.unsaved_by.add(peer.who)
            self.dirty_at = time.monotonic()
            self._bump()
        return True

    async def merge_disk(self, base: str, disk: str, *, client_id: str, who: str, name: str,
                         kind: str) -> bool:
        """Bring a change made on disk (from `base` to `disk`) into the document,
        keeping what the people typed meanwhile. True when anything changed.
        The caller holds the lock: the comparing is done beside the loop."""
        edits = [] if disk == self.text else await asyncio.to_thread(merge3, base, self.text, disk)
        self.disk_text = disk
        self.disk_sha = _sha(disk)
        if not edits:
            if not self.unsaved():
                self.disk_version = self.version
            return False
        self.disk_version = None
        self.agent_change(edits, client_id, who, name, kind)
        if not self.unsaved():
            self.disk_version = self.version
        return True


_docs: Dict[Tuple[str, str], LiveDoc] = {}


def doc_for(room: str, path: str) -> Optional[LiveDoc]:
    """The live document of `path` in `room`: a workstation account, or a
    shared project's `project:<id>` (`B2565`)."""
    d = _docs.get((room, path))
    return None if d is None or d.gone else d


def docs_of(account: str, rooms: Iterable[str] = ()) -> List[LiveDoc]:
    """The account's own documents, and those of the shared projects in `rooms`."""
    keys = {account, *rooms}
    return [d for (a, _p), d in list(_docs.items()) if a in keys and not d.gone]


def people_in(room: str, root: str) -> List[Dict[str, Any]]:
    """`B2565`. The people with a file of the project at `root` open now, one
    line each, and the files they have open: what the Code window's strip
    shows beside the agents."""
    now = time.monotonic()
    seen: Dict[str, Dict[str, Any]] = {}
    prefix = root.rstrip("/") + "/"
    if not any(r == room and not d.gone for (r, _p), d in list(_docs.items())):
        return _people_elsewhere(room, prefix, now)
    for (r, path), d in sorted(_docs.items()):
        if r != room or d.gone or not path.startswith(prefix):
            continue
        for p in d.peers.values():
            if p.kind != "person" or now - p.seen > PEER_GONE_S:
                continue
            line = seen.setdefault(p.who, {"name": p.name, "files": [], "color": p.color})
            rel = path[len(prefix):]
            if rel not in line["files"]:
                line["files"].append(rel)
    return [seen[k] for k in sorted(seen)]


def line_ending(data: bytes) -> str:
    """`B2442`: the ending most of a file's lines use, so it is written back the
    way it came: a Windows file stays CRLF."""
    crlf = data.count(b"\r\n")
    return "\r\n" if crlf and crlf * 2 >= data.count(b"\n") else "\n"


def on_disk(text: str, eol: str) -> str:
    """The text as the file holds it: `text` with `eol` between its lines."""
    return text.replace("\n", eol) if eol != "\n" else text


async def _read_disk(client, account: str, path: str) -> Optional[str]:
    """The file's text now; None when it isn't there, isn't text or is too big."""
    got = await _read_disk_eol(client, account, path)
    return got[0] if got else None


async def _read_disk_eol(client, account: str, path: str) -> Optional[Tuple[str, str]]:
    """The file's text now (with `\n` lines) and its line ending."""
    from src.workstation_client import WorkstationError
    try:
        got = await client.read(account, path, max_bytes=LIVE_MAX_BYTES + 1)
    except WorkstationError as e:
        if e.code == "not_found":
            return None
        raise
    data: bytes = got["data"]
    if got.get("truncated") or len(data) > LIVE_MAX_BYTES or b"\0" in data[:8000]:
        return None
    try:
        return data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n"), line_ending(data)
    except UnicodeDecodeError:
        return None


# ── hot exit (`code-ide` P37, `B2573`, `src/code_hot_exit.py`) ───────────────

def _forget_kept(doc: LiveDoc) -> None:
    from src import code_hot_exit as HX
    HX.drop(doc.room, doc.path)


def _keep_soon(doc: LiveDoc) -> None:
    """A moment after the text last changed, keep it in Pantheon's data folder
    if it differs from the file, or let the kept copy go if it no longer does."""
    try:
        doc._bind()
    except RuntimeError:
        return   # no loop: nothing typed through the routes
    doc.keep_at = time.monotonic()
    if doc._keep_task is not None and not doc._keep_task.done():
        return
    from src import code_hot_exit as HX

    async def later():
        try:
            while True:
                await asyncio.sleep(HX.KEEP_DELAY_S)
                if doc.gone:
                    return
                if time.monotonic() - doc.keep_at < HX.KEEP_DELAY_S:
                    continue
                if doc.unsaved():
                    text, base, eol = doc.text, doc.disk_text, doc.eol
                    await asyncio.to_thread(HX.keep, doc.room, doc.path, text=text, base=base, eol=eol)
                    if not doc.unsaved() or doc.let_go:
                        # Saved, or let go, while it was being kept: no copy outlives that.
                        # (`B2600`: not merely gone. A tab closed while its write was cut
                        # leaves the document gone and its text unsaved, and that text
                        # is exactly what hot exit is for.)
                        await asyncio.to_thread(HX.drop, doc.room, doc.path)
                else:
                    await asyncio.to_thread(HX.drop, doc.room, doc.path)
                if time.monotonic() - doc.keep_at >= HX.KEEP_DELAY_S:
                    return
        except Exception as e:  # noqa: BLE001 — the next change keeps it again
            logger.warning("live document %s: unsaved text not kept: %s", doc.path, type(e).__name__)

    doc._keep_task = asyncio.get_running_loop().create_task(later())


def _keep_now(doc: LiveDoc) -> None:
    """`B2600`: keep the unsaved text at once, without the keep delay. For a
    write that was cut on the way to the file while the document is going: the
    delayed keep would find it gone and the text typed in the last moment
    would be lost."""
    from src import code_hot_exit as HX
    if doc.unsaved() and not doc.let_go:
        HX.keep(doc.room, doc.path, text=doc.text, base=doc.disk_text, eol=doc.eol)


def _restore_kept(doc: LiveDoc) -> None:
    """A document just made from its file: put back unsaved text kept for it."""
    from src import code_hot_exit as HX
    kept = HX.recall(doc.room, doc.path)
    if kept is None:
        return
    text = HX.restored_text(kept, doc.disk_text)
    if text is None or len(text.encode("utf-8")) > LIVE_MAX_BYTES:
        HX.drop(doc.room, doc.path)
        return
    doc.text = text
    doc.disk_version = None
    doc.unsaved_by.add("")
    doc.restored = {"at": kept["at"], "merged": kept["base"] != doc.disk_text}


def _record_soon(doc: LiveDoc, data: bytes, *, kind: str, who: str = "",
                 before: Optional[bytes] = None) -> None:
    """`B2574`: put what was just written in the file's local timeline, without
    holding up the write (`src/code_history.py`)."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    client, account, path = doc.client, doc.account, doc.path

    async def go():
        from src import code_history as H
        from src.agent_tools.workstation_tools import _home_path
        try:
            home = await _home_path(client, account)
            await H.record(client, account, home, path, data, kind=kind, who=who, before=before)
        except Exception as e:  # noqa: BLE001 — the file is written; only its timeline misses a step
            logger.info("live document %s: not put in its timeline: %s", path, type(e).__name__)

    _timeline_tasks.add(t := loop.create_task(go()))
    t.add_done_callback(_timeline_tasks.discard)


_timeline_tasks: "set[asyncio.Task]" = set()


async def flush(doc: LiveDoc, *, kind: str = "auto", who: str = "") -> bool:
    """Write the document to disk if it differs; True when it wrote. What
    something else wrote there meanwhile is merged first, not written over."""
    async with doc.lock:
        if doc.drafts:
            return False
        if doc.unsaved():
            await check_disk_locked(doc)
        return await _flush_locked(doc, kind=kind, who=who)


async def _flush_locked(doc: LiveDoc, *, kind: str = "auto", who: str = "") -> bool:
    doc.dirty_at = None
    if doc.text == doc.disk_text:
        doc.unsaved_by.clear()
        return False
    text = doc.text
    data = on_disk(text, doc.eol).encode("utf-8")
    from src import code_acp
    async with code_acp.person_write(doc.account, doc.path, doc.path):   # `B2943`
        await doc.client.write(doc.account, doc.path, data, make_dirs=True)
    _record_soon(doc, data, kind=kind, who=who, before=on_disk(doc.disk_text, doc.eol).encode("utf-8"))
    doc.disk_text = text
    doc.disk_version = doc.version
    doc.disk_sha = _sha(text)
    doc.unsaved_by.clear()
    _forget_kept(doc)   # `B2573`: the file holds it now
    doc._bump()   # `B2443`: editors waiting on a pull see it saved
    return True


def _schedule_flush(doc: LiveDoc) -> None:
    doc._bind()
    if doc._flush_task is not None and not doc._flush_task.done():
        return

    async def later():
        try:
            while True:
                await asyncio.sleep(FLUSH_DELAY_S)
                if doc.gone:
                    return
                if doc.hold:
                    continue
                if doc.dirty_at is None:
                    return
                if time.monotonic() - doc.dirty_at < FLUSH_DELAY_S:
                    continue
                if not doc.autosaves():
                    return   # `B2443`: nobody asked for it; Save or Ctrl+S writes it
                await flush(doc)
                return
        except Exception as e:  # noqa: BLE001 — the next change or save writes it
            logger.info("live document %s: not written: %s", doc.path, type(e).__name__)

    doc._flush_task = asyncio.get_running_loop().create_task(later())


async def _restore_saved(doc: LiveDoc, disk: str) -> bool:
    """Never fold an unreviewed write back in as a terminal edit after an IO error."""
    if doc.quarantined is None:
        return False
    replaced = disk == doc.quarantined
    if replaced:
        data = on_disk(doc.disk_text, doc.eol).encode("utf-8")
        from src import code_acp
        async with code_acp.person_write(doc.account, doc.path, doc.path):   # `B2943`: not an outside agent's
            await doc.client.write(doc.account, doc.path, data, make_dirs=True)
    doc.quarantined = None
    return replaced


async def check_disk(doc: LiveDoc, *, force: bool = False) -> bool:
    """Read the file again and merge in a change made outside the editor."""
    if doc.hold or (not force and time.monotonic() - doc.last_check < DISK_CHECK_S):
        return False
    async with doc.lock:
        if doc.hold or doc.gone:  # a tool may have started while we waited
            return False
        doc.last_check = time.monotonic()
        disk = await _read_disk(doc.client, doc.account, doc.path)
        if disk is None or await _restore_saved(doc, disk) or _sha(disk) == doc.disk_sha:
            return False
        return await doc.merge_disk(doc.disk_text, disk, client_id="workstation", who=WORKSTATION,
                                    name=WORKSTATION, kind="workstation")


# ── what the routes call ─────────────────────────────────────────────────────

def _autosave(raw: Any, name: str = "autosave") -> Optional[bool]:
    """`B2443`: an editor's autosave choice, when it sent one."""
    if raw is None:
        return None
    if isinstance(raw, bool):   # JSON's own true and false, nothing spelled
        return raw
    raise LiveError(400, f"“{name}” is true or false.")


def _client_id(raw: Any) -> str:
    cid = str(raw or "").strip()
    if not cid or len(cid) > 40 or not all(c.isalnum() or c in "-_" for c in cid):
        raise LiveError(400, "“client” names this editor: letters, digits, - and _.")
    return cid


async def join(client, account: str, path: str, *, user: str, name: str, client_id: Any,
               autosave: Any = None, room: Optional[str] = None, viewer: bool = False) -> Dict[str, Any]:
    """Open `path`'s live document for `user`'s editor (made from disk the
    first time): its text and version, and who else is in it. `account` is
    the one the file is read and written as; `room` what the document is
    keyed by, the account itself unless it is a shared project's; a `viewer`'s
    window never writes what an editor has not saved."""
    cid = _client_id(client_id)
    auto = False if viewer else _autosave(autosave)
    key = room or account
    while True:
        doc = doc_for(key, path)
        if doc is None:
            got = await _read_disk_eol(client, account, path)
            if got is None:
                raise LiveError(415, "This file isn't text the editor can share live.")
            made = LiveDoc(account, path, client, got[0], room=key)
            made.eol = got[1]
            doc = _docs.setdefault((key, path), made)
            if doc.gone:
                doc = _docs[(key, path)] = made
        async with doc.lock:
            if doc.gone:
                continue        # its last editor left while this one waited: open it anew
            return await _join_locked(doc, cid, user, name, auto, viewer)


async def _join_locked(doc: LiveDoc, cid: str, user: str, name: str, auto: Optional[bool],
                       viewer: bool) -> Dict[str, Any]:
    if doc.fresh:
        doc.fresh = False       # one editor puts it back, and any other gets it so
        try:
            await asyncio.to_thread(_restore_kept, doc)
        except Exception as e:  # noqa: BLE001 — the file opens as it is; the copy stays
            logger.warning("live document %s: unsaved text not restored: %s", doc.path, type(e).__name__)
    doc._forget_old()
    peer = doc.peers.get(cid)
    if peer is None:
        if sum(1 for p in doc.peers.values() if p.kind == "person") >= PEERS_MAX:
            raise LiveError(429, "Too many editors have this file open.")
        peer = doc.peers[cid] = Peer(cid, user, name or user, "person", doc.color_for())
    elif peer.who != user:
        raise LiveError(403, "That editor belongs to someone else.")
    peer.seen = time.monotonic()
    peer.viewer = viewer
    if auto is not None:
        peer.autosave = auto
    doc._bump()
    _roster_soon()
    out = {"version": doc.version, "text": doc.text, "client": cid, "color": peer.color,
           "peers": doc.peer_list(cid), "unsaved": doc.unsaved()}
    out["activity"] = doc.activity()
    if doc.unsaved():
        out["disk"] = doc.disk_text   # `B2573`: what the file holds, for the editor's marks
    if doc.restored is not None:
        out["restored"], doc.restored = doc.restored, None   # said once, to who opened it
    return out


def _peer(doc: LiveDoc, cid: str, user: str) -> Peer:
    peer = doc.peers.get(cid)
    if peer is None or peer.who != user or peer.kind != "person":
        raise LiveError(409, "Open the file again: this editor isn't in it.")
    peer.seen = time.monotonic()
    return peer


def _sel(raw: Any, version: int) -> Optional[Dict[str, int]]:
    if not isinstance(raw, dict):
        return None
    try:
        a, h = int(raw.get("anchor")), int(raw.get("head"))
    except (TypeError, ValueError):
        return None
    if a < 0 or h < 0:
        return None
    return {"anchor": a, "head": h, "version": version}


async def push(account: str, path: str, *, user: str, client_id: Any, version: Any,
               updates: Any, sel: Any = None, autosave: Any = None) -> Dict[str, Any]:
    """`account` is the document's room (`doc_for`)."""
    doc = doc_for(account, path)
    if doc is None:
        raise LiveError(409, "Open the file again: nobody has it open live.")
    cid = _client_id(client_id)
    if not isinstance(updates, list) or len(updates) > PUSH_MAX:
        raise LiveError(400, f"“updates” is a list of up to {PUSH_MAX} changes.")
    try:
        v = int(version)
    except (TypeError, ValueError):
        raise LiveError(400, "“version” is the version the changes were made on.")
    auto = _autosave(autosave)
    async with doc.lock:
        if doc.gone:
            raise LiveError(409, "Open the file again: nobody has it open live.")
        peer = _peer(doc, cid, user)
        peer.viewer = False     # only an editor's changes reach this
        if auto is not None:
            peer.autosave = auto
        ok = doc.push(v, updates, peer)
        if ok:
            s = _sel(sel, doc.version)
            if s is not None:
                peer.sel = s
                doc._bump()
    if ok and updates:
        _keep_soon(doc)   # `B2573`
        if doc.autosaves():
            _schedule_flush(doc)
    return {"ok": ok, "version": doc.version, "unsaved": doc.unsaved()}


async def pull(account: str, path: str, *, user: str, client_id: Any, version: Any,
               wait_s: float = 0.0, sel: Any = None, seen_peers: Any = None) -> Dict[str, Any]:
    """The changes after `version` (waiting up to `wait_s` for some), and who
    is in the file. `{"reset": true, ...}` when the editor is too far behind."""
    doc = doc_for(account, path)
    if doc is None:
        raise LiveError(409, "Open the file again: nobody has it open live.")
    cid = _client_id(client_id)
    try:
        v = int(version)
    except (TypeError, ValueError):
        raise LiveError(400, "“version” is the version this editor has.")
    async with doc.lock:
        peer = _peer(doc, cid, user)
        if sel is not None:
            s = _sel(sel, v) if v == doc.version else None
            if s is not None and s != peer.sel:
                peer.sel = s
                doc._bump()
    deadline = time.monotonic() + max(0.0, min(float(wait_s or 0), PULL_WAIT_MAX_S))
    marker = str(seen_peers or "")
    while True:
        try:
            await check_disk(doc)
        except Exception as e:  # noqa: BLE001 — the next look tries again
            logger.info("live document %s: disk not read: %s", doc.path, type(e).__name__)
        got = doc.since(v)
        if got is None:
            return {"reset": True, "version": doc.version, "text": doc.text,
                    "peers": doc.peer_list(cid), "unsaved": doc.unsaved(), "activity": doc.activity()}
        peers = doc.peer_list(cid)
        # `B2443`: a save by anyone changes the mark, so a waiting editor hears of it.
        # Don't retransmit a whole conversation on each keystroke. A
        # prepared proposal also becomes stale on the first later edit.
        ready = any(p.ready == doc.version for p in doc.proposals.values())
        activity_key = f":{doc.sequence}:{doc.saved_revision()}:{int(ready)}"
        # Keep the final save flag for existing clients. Only the activity
        # key before it determines whether to send the discussion again.
        sig = _peers_sig(peers) + activity_key + ("u" if doc.unsaved() else "s")
        if got or sig != marker or time.monotonic() >= deadline:
            return {"updates": got, "version": doc.version, "peers": peers, "peers_sig": sig,
                    "unsaved": doc.unsaved(),
                    **({} if marker[:-1].endswith(activity_key) else {"activity": doc.activity()})}
        doc._bind()
        ev = doc._event
        assert ev is not None
        left = deadline - time.monotonic()
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(ev.wait(), timeout=max(0.05, min(left, DISK_CHECK_S)))
        _peer(doc, cid, user)


def _peers_sig(peers: List[Dict[str, Any]]) -> str:
    return hashlib.sha1(repr(sorted((p["id"], p["kind"], p.get("name"), p.get("typed"),
                                     p.get("viewer"), p.get("same_user"), repr(p["sel"])) for p in peers))
                        .encode()).hexdigest()[:16]



async def review(account: str, path: str, *, user: str, client_id: Any,
                 action: str, proposal: Any = None, version: Any = None,
                 message: Any = None, viewer: bool = False) -> Dict[str, Any]:
    """The shared file's snapshots, discussion and agent proposals. No client
    can supply the replacement text, the author, a room, or the file base."""
    doc = doc_for(account, path)
    if doc is None:
        raise LiveError(409, "The live file has closed.")
    async with doc.lock:
        peer = _peer(doc, _client_id(client_id), user)
        if action != "inspect" and (viewer or peer.viewer):
            raise LiveError(403, "Only editors can change this file or its discussion.")
        if doc.gone:
            raise LiveError(409, "The live file has closed.")
        if action == "message":
            if not isinstance(message, str) or not 0 < len(message.strip()) <= 1000:
                raise LiveError(400, "Write a message of up to 1,000 characters.")
            doc.messages.append({"id": uuid.uuid4().hex, "author": peer.name,
                                 "text": message.strip(), "version": doc.version})
            del doc.messages[:-50]
            doc.publish()
            return {"ok": True}
        if not doc.hold:
            await check_disk_locked(doc)
        if action != "inspect" and (type(version) is not int or version != doc.version):
            raise LiveError(409, "The file changed. Review the latest shared text.")
        if action == "inspect" and proposal is None:
            return {"shared": doc.text, "saved": doc.disk_text,
                    "version": doc.version, "saved_version": doc.saved_revision()}
        p = doc.proposals.get(str(proposal))
        if p is None:
            raise LiveError(409, "This proposal is no longer open.")
        if action == "refresh":
            candidate = await asyncio.to_thread(_combine, p.base, doc.text, p.incoming)
            if candidate is None:
                raise LiveError(409, "Both edits change the same text. Keep the shared line and edit it manually.")
            if len(candidate.encode("utf-8")) > LIVE_MAX_BYTES:
                raise LiveError(413, "The combined change is too large to edit live.")
            prepared_line = await asyncio.to_thread(p.target.line_in, p.base, candidate)
            p.ready = doc.version
            p.candidate = candidate
            p.prepared_line = prepared_line
            p.prepared_sample = _sample(candidate, prepared_line)
            doc.publish()
        elif action in ("keep", "apply"):
            if action == "apply":
                if doc.hold or p.ready != doc.version or p.candidate is None:
                    raise LiveError(409, "The proposal needs a fresh review before it can be applied.")
                edits = await asyncio.to_thread(diff, doc.text, p.candidate)
                if edits:
                    doc.agent_change(edits, "agent-" + _slug(p.key), "agent:" + p.key, p.name, "agent")
                    doc.unsaved_by.add(user)
                    if doc.autosaves():
                        _schedule_flush(doc)
            del doc.proposals[p.id]
            doc.publish()
            return {"ok": True, "version": doc.version}
        elif action != "inspect":
            raise LiveError(400, "Choose a review action.")
        ready = p.ready == doc.version and p.candidate is not None
        saved_line = await asyncio.to_thread(p.target.line_in, p.base, doc.disk_text)
        return {"version": doc.version, "saved_version": doc.saved_revision(),
                "base_line": p.target.base_line, "saved_line": saved_line,
                "proposed_line": p.prepared_line if ready else p.target.incoming_line,
                "shared": doc.text, "saved": doc.disk_text, "base": p.base,
                "proposed": p.candidate if ready else p.incoming, "proposal": p.summary(doc.version)}


async def save(account: str, path: str, *, user: str, client_id: Any) -> Dict[str, Any]:
    """Write the document to disk now (Ctrl+S)."""
    doc = doc_for(account, path)
    if doc is None:
        raise LiveError(409, "Open the file again: nobody has it open live.")
    async with doc.lock:
        _peer(doc, _client_id(client_id), user)
        if doc.drafts:
            raise LiveError(423, "An agent is writing this file. Your typing is still shared. Save again when it finishes.")
        await check_disk_locked(doc)
        await _flush_locked(doc, kind="save", who=user)
        # The file's own hash, endings and all, so a later plain save's base matches it.
        return {"version": doc.version, "sha256": _sha(on_disk(doc.disk_text, doc.eol)),
                "unsaved": doc.unsaved()}


async def check_disk_locked(doc: LiveDoc) -> None:
    disk = await _read_disk(doc.client, doc.account, doc.path)
    doc.last_check = time.monotonic()
    if disk is not None and not await _restore_saved(doc, disk) and _sha(disk) != doc.disk_sha:
        await doc.merge_disk(doc.disk_text, disk, client_id="workstation", who=WORKSTATION,
                             name=WORKSTATION, kind="workstation")


async def leave(account: str, path: str, *, user: str, client_id: Any,
                save: Any = True, viewer: bool = False) -> Dict[str, Any]:
    """This editor closed the file. The last person out writes it and lets it go,
    unless they chose not to save (`B2443`: Don't save, or autosave off). That
    is said of what they typed: text of somebody who left without a word (a
    laptop that slept) is kept for them, as it is when a `viewer` is last.
    The last one who would have written it writes it too, though others still
    have it open: they only read, or save by hand."""
    doc = doc_for(account, path)
    if doc is None:
        return {"left": True}
    cid = _client_id(client_id)
    keep = _autosave(save, "save")
    keep = (True if keep is None else keep) and not viewer
    async with doc.lock:
        if not keep and not viewer:
            doc.unsaved_by -= {user, ""}
        peer = doc.peers.get(cid)
        writes = False
        if peer is not None and peer.who == user:
            del doc.peers[cid]
            doc._bump()
            _roster_soon()
            writes = not doc.editors() or (peer.autosave and not doc.autosaves())
        if not doc.people() or (keep and writes):
            if doc.drafts:
                # The tool can already have written its bytes. Only its
                # finish can tell whether they belong in the shared text.
                doc.exit_after_tool = (keep, user)
                if keep or doc.unsaved_by:
                    await asyncio.to_thread(_keep_now, doc)
            else:
                await _settle_leave(doc, keep, user)
    return {"left": True}


async def _settle_leave(doc: LiveDoc, keep: bool, user: str) -> None:
    """Called with the room locked. Someone may have rejoined during a tool."""
    if doc.people():
        if keep and doc.unsaved():
            await check_disk_locked(doc)
            await _flush_locked(doc, kind="save", who=user)
    else:
        try:
            if keep:
                try:
                    if doc.unsaved():
                        await check_disk_locked(doc)
                    await _flush_locked(doc, kind="save", who=user)
                except BaseException:
                    # `B2600`: the write was cut (the workstation went mid-save).
                    # The document goes with this tab, so keep its text now: the
                    # next open puts it back as unsaved.
                    await asyncio.to_thread(_keep_now, doc)
                    raise
            elif doc.unsaved_by:
                await asyncio.to_thread(_keep_now, doc)
            else:
                # `B2573`: Don't save, or autosave off and not saved: they let it go.
                doc.let_go = True
                await asyncio.to_thread(_forget_kept, doc)
        finally:
            doc.gone = True
            _docs.pop((doc.room, doc.path), None)


# ── agents (`run_in_workstation`) ────────────────────────────────────────────

def _made_from(disk: str, before: str, saved: str) -> str:
    """What `disk` was written from: the file as it was `before` the tool ran, or
    as somebody `saved` it while it did, whichever it is nearer to. Merged from
    the other one, the save would be counted twice, or taken back."""
    def far(base: str) -> int:
        return sum(b - a + len(ins) for a, b, ins in diff(base, disk))
    return before if saved == before or far(before) < far(saved) else saved


class AgentTurn:
    """An agent's tool at work in `account`: the documents are written out and
    held before it, and each file it wrote is merged into its document after."""

    def __init__(self, account: str, agent_key: str, agent_name: str):
        self.account = account
        self.key = agent_key
        self.name = agent_name
        self.id = uuid.uuid4().hex
        self.versions: Dict[LiveDoc, int] = {}
        self.bases: Dict[LiveDoc, str] = {}
        self.conflicts: set = set()
        self.docs: List[Tuple[LiveDoc, str]] = []   # each held document, and its disk text

    async def __aenter__(self) -> "AgentTurn":
        for doc in docs_of(self.account, _shared_rooms(self.account)):
            try:
                async with doc.lock:
                    if not doc.hold:
                        await check_disk_locked(doc)
                        await _flush_locked(doc)
                    doc.hold += 1
                    self.versions[doc] = doc.version
                    self.bases[doc] = doc.disk_text
                    self.docs.append((doc, doc.disk_text))
            except Exception as e:  # noqa: BLE001 — an unwritable document is left as it is
                logger.info("live document %s: not written before a tool: %s",
                            doc.path, type(e).__name__)
        return self

    async def __aexit__(self, *exc) -> None:
        await self.finish(())

    async def preview(self, path: str, text: str, base: Optional[str] = None) -> None:
        """Called after the tool's normal access and content checks, before
        writing. Publish only the intended file change, never model tokens."""
        for doc, before in self.docs:
            if doc.path != path or doc.gone:
                continue
            async with doc.lock:
                if doc.drafts.keys() - {self.id}:
                    raise LiveError(409, "Another agent is writing this file.")
                if (len(doc.proposals) >= 4 or doc.quarantined is not None
                        or any(p.key == self.key for p in doc.proposals.values())):
                    raise LiveError(409, "Resolve this file’s pending reviews before writing again.")
                original = before if base is None else base.replace("\r\n", "\n")
                incoming = text.replace("\r\n", "\n")
                if original == incoming:
                    continue
                if max(len(incoming.encode()), len(original.encode())) > LIVE_MAX_BYTES:
                    raise LiveError(413, "This edit is too large for an open live file.")
                if await self._conflict(doc, original, incoming):
                    raise LiveError(409, "A teammate edited that line. Your proposal is held for review. Do not retry the write.")
                edits = await asyncio.to_thread(diff, original, incoming)
                if edits:
                    line = original.count("\n", 0, edits[0][0]) + 1
                    doc.drafts[self.id] = {"name": self.name, "line": line, "base": self.versions[doc],
                                           "preview": _sample(incoming, line)}
                    doc.publish()

    async def _conflict(self, doc: LiveDoc, base: str, incoming: str) -> bool:
        if doc.gone:
            return False
        target = await asyncio.to_thread(_overlap, base, doc.text, incoming)
        if target is None:
            return False
        rev = self.versions[doc]
        # Attribute the conflict to a writer only when the changes since this base have one author.
        recent = doc.since(rev)
        names = {u["who"] for u in recent or []}
        author = next(iter(names)) if len(names) == 1 else ""
        if base != self.bases[doc]:
            rev = None  # the agent read an earlier copy, not this turn's snapshot
            author = ""
        doc.hold_proposal(_Proposal(uuid.uuid4().hex, self.name, self.key, base, rev, incoming, target, author))
        self.conflicts.add(doc.path)
        return True

    async def finish(self, written: Iterable[str]) -> None:
        wrote = set(written or ())
        docs, self.docs = self.docs, []
        for doc, before in docs:
            try:
                async with doc.lock:
                    if doc.drafts.pop(self.id, None) is not None:
                        doc.publish()
                    if doc.drafts:
                        continue
                    disk = await _read_disk(doc.client, doc.account, doc.path)
                    doc.last_check = time.monotonic()
                    if disk is not None and _sha(disk) != doc.disk_sha:
                        base = await asyncio.to_thread(_made_from, disk, before, doc.disk_text)
                        if doc.path in wrote:
                            # A person can type between preview and write, even
                            # while the formatter runs. Recheck under the same
                            # lock as the merge and restore only the saved bytes.
                            if await self._conflict(doc, before, disk):
                                doc.quarantined = disk
                                await _restore_saved(doc, disk)
                                continue
                            # `B2574`: what the agent wrote, as it wrote it, in the file's timeline.
                            _record_soon(doc, on_disk(disk, doc.eol).encode("utf-8"), kind="agent",
                                         who=self.name or self.key,
                                         before=on_disk(before, doc.eol).encode("utf-8"))
                            await doc.merge_disk(base, disk, client_id=f"agent-{_slug(self.key)}",
                                                 who=f"agent:{self.key}", name=self.name, kind="agent")
                        else:
                            await doc.merge_disk(base, disk, client_id="workstation", who=WORKSTATION,
                                                 name=WORKSTATION, kind="workstation")
                    # What the people typed while the tool ran goes to disk too, unless
                    # the last of them has closed the file and settled that already.
                    if not doc.gone and not doc.exit_after_tool and doc.path not in self.conflicts:
                        await _flush_locked(doc)
            except Exception as e:  # noqa: BLE001 — the disk check merges it later
                logger.info("live document %s: not merged after a tool: %s",
                            doc.path, type(e).__name__)
            finally:
                doc.hold = max(0, doc.hold - 1)
                if doc.exit_after_tool and not doc.drafts:
                    async with doc.lock:
                        if doc.exit_after_tool and not doc.drafts and not doc.gone:
                            pending, doc.exit_after_tool = doc.exit_after_tool, None
                            try:
                                await _settle_leave(doc, *pending)
                            except Exception as e:  # the unsaved text was kept at close
                                logger.info("live document %s: deferred close failed: %s",
                                            doc.path, type(e).__name__)


def _shared_rooms(account: str) -> List[str]:
    """`B2565`: the shared projects an agent's account edits; none when the
    database can't say (the agent's own documents are still held)."""
    try:
        from src.code_projects import rooms_of
        return rooms_of(account)
    except Exception as e:  # noqa: BLE001 — never stops a tool
        logger.info("shared projects not read before a tool: %s", type(e).__name__)
        return []


def _slug(s: str) -> str:
    out = "".join(c if c.isalnum() or c in "-_" else "-" for c in (s or "chat"))[:32]
    return out or "chat"


def agent_turn(account: str, agent: Optional[str], name: str):
    """The hold around one agent's tool: here, or, on a copy that doesn't keep
    the live documents, on the copy that does (`B2569`)."""
    if elsewhere():
        return FarAgentTurn(account, agent or "chat", name)
    return AgentTurn(account, agent or "chat", name)


# ── other copies of Pantheon (`B2569`) ───────────────────────────────────────

#: How often the copy keeping the documents says who is in each project's files.
ROSTER_EVERY = 10.0
#: How long a copy waits for the documents to be written out before an agent's tool.
FAR_HOLD_WAIT_S = 5.0
#: How long a hold asked for by another copy lasts if its tool never says it ended.
FAR_TURN_MAX_S = 900.0
#: The most bytes of written paths sent with a finished tool; the rest merge as
#: "your workstation".
FAR_WRITTEN_BYTES = 5000

#: room -> (when heard, [{path, who, name, color}]), from the copy keeping the documents.
_rooms_elsewhere: Dict[str, Tuple[float, List[Dict[str, Any]]]] = {}
#: Rooms this copy last said had people, so emptying one is said too.
_rooms_told: set = set()
#: Holds taken for another copy's tool: id -> (the turn, when).
_far_turns: Dict[str, Tuple[AgentTurn, float]] = {}
_roster_task: Optional[asyncio.Task] = None


def elsewhere() -> bool:
    """True on a copy that passes live editing to another (`src/leader_forward.py`)."""
    try:
        from src import bus, leader
        return bus.shared() and not leader.is_leader()
    except Exception:  # noqa: BLE001 — a copy that can't tell keeps its own documents
        return False


def _people_elsewhere(room: str, prefix: str, now: float) -> List[Dict[str, Any]]:
    got = _rooms_elsewhere.get(room)
    if not got or now - got[0] > PEER_GONE_S:
        return []
    seen: Dict[str, Dict[str, Any]] = {}
    for e in got[1]:
        path = str(e.get("path") or "")
        if not path.startswith(prefix):
            continue
        line = seen.setdefault(str(e.get("who") or ""), {"name": str(e.get("name") or ""),
                                                          "files": [], "color": e.get("color", 0)})
        rel = path[len(prefix):]
        if rel not in line["files"]:
            line["files"].append(rel)
    return [seen[k] for k in sorted(seen)]


def _rosters() -> Dict[str, List[Dict[str, Any]]]:
    now = time.monotonic()
    out: Dict[str, List[Dict[str, Any]]] = {}
    for (room, path), d in sorted(_docs.items()):
        if d.gone:
            continue
        for p in d.peers.values():
            if p.kind == "person" and now - p.seen <= PEER_GONE_S:
                out.setdefault(room, []).append({"path": path, "who": p.who, "name": p.name,
                                                 "color": p.color})
    return out


def tell_rosters() -> int:
    """Say who is in each room's files, and that a room emptied. Messages that
    would be too big are split. The number of messages said."""
    from src import bus
    if not bus.shared() or elsewhere():
        return 0
    rosters = _rosters()
    for room in list(_rooms_told - set(rosters)):
        rosters[room] = []
    sent = 0
    for room, entries in rosters.items():
        chunks = [entries[i:i + 40] for i in range(0, len(entries), 40)] or [[]]
        for n, chunk in enumerate(chunks):
            if bus.publish("live", {"roster": room, "people": chunk, "more": n > 0}):
                sent += 1
    _rooms_told.clear()
    _rooms_told.update(r for r, e in rosters.items() if e)
    return sent


def _roster_soon() -> None:
    """Someone opened or closed a file: say so in a moment, once."""
    global _roster_task
    try:
        from src import bus
        if not bus.shared():
            return
        if _roster_task is not None and not _roster_task.done():
            return

        async def later():
            await asyncio.sleep(0.5)
            tell_rosters()
        _roster_task = asyncio.get_running_loop().create_task(later())
    except Exception as e:  # noqa: BLE001 — the next round says it
        logger.info("people in files not told to the other copies: %s", type(e).__name__)


async def _heard(body: Dict[str, Any], origin: str) -> Optional[Dict[str, Any]]:
    """What another copy said on `live`."""
    if "roster" in body:
        room = str(body.get("roster") or "")
        people = [e for e in (body.get("people") or []) if isinstance(e, dict)]
        if body.get("more") and room in _rooms_elsewhere:
            _rooms_elsewhere[room] = (time.monotonic(), _rooms_elsewhere[room][1] + people)
        else:
            _rooms_elsewhere[room] = (time.monotonic(), people)
        return None
    op = body.get("turn")
    if op not in ("hold", "finish") or elsewhere():
        return None   # only the copy keeping the documents answers
    tid = str(body.get("id") or "")
    if not tid:
        return None
    if op == "hold":
        turn = AgentTurn(str(body.get("account") or ""), str(body.get("agent") or "chat"),
                         str(body.get("name") or "Code chat"))
        if not turn.account:
            return None
        await turn.__aenter__()
        _far_turns[tid] = (turn, time.monotonic())
        return {"held": len(turn.docs)}
    got = _far_turns.pop(tid, None)
    if got is None:
        return {"held": 0}
    written = [str(p) for p in (body.get("written") or []) if isinstance(p, str)]
    await got[0].finish(written)
    if got[0].conflicts:
        return {"merged": False, "review": True}
    return {"merged": True}


async def let_go_of_stale_turns(now: Optional[float] = None) -> int:
    """Holds asked for by a copy that never said its tool ended (it stopped):
    merged as the workstation's and let go after `FAR_TURN_MAX_S`."""
    now = time.monotonic() if now is None else now
    n = 0
    for tid, (turn, at) in list(_far_turns.items()):
        if now - at > FAR_TURN_MAX_S:
            _far_turns.pop(tid, None)
            await turn.finish(())
            n += 1
    return n


async def keep_telling() -> None:
    """While copies share a line: the rosters every `ROSTER_EVERY` seconds,
    and holds a stopped copy left let go."""
    from src import bus
    from src.jitter import sleep_jittered
    if not bus.shared():
        return
    while True:
        try:
            tell_rosters()
            await let_go_of_stale_turns()
        except Exception as e:  # noqa: BLE001 — the next round tries again
            logger.info("live editing not told to the other copies: %s", type(e).__name__)
        await sleep_jittered(ROSTER_EVERY)


def _written_to_send(written: Iterable[str]) -> List[str]:
    out: List[str] = []
    size = 0
    for p in written or ():
        size += len(str(p).encode("utf-8")) + 4
        if size > FAR_WRITTEN_BYTES:
            break
        out.append(str(p))
    return out


class FarAgentTurn:
    """An agent's tool on a copy that doesn't keep the live documents: the
    copy that does writes them out and holds them before, and merges after
    (`B2569`). With no answer in `FAR_HOLD_WAIT_S`, the tool runs as it would
    with no document open, and the disk check merges what it wrote."""

    def __init__(self, account: str, agent_key: str, agent_name: str):
        self.account = account
        self.key = agent_key
        self.name = agent_name
        self.id = uuid.uuid4().hex
        self.held = False
        self.conflicts = False

    async def __aenter__(self) -> "FarAgentTurn":
        from src import bus
        got = await bus.ask("live", {"turn": "hold", "id": self.id, "account": self.account,
                                     "agent": self.key, "name": self.name}, wait=FAR_HOLD_WAIT_S)
        self.held = isinstance(got, dict) and "held" in got
        return self

    async def __aexit__(self, *exc) -> None:
        await self.finish(())

    async def finish(self, written: Iterable[str]) -> None:
        if not self.held:
            return
        self.held = False
        from src import bus
        reply = await bus.ask("live", {"turn": "finish", "id": self.id,
                                       "written": _written_to_send(written)}, wait=FAR_HOLD_WAIT_S)
        self.conflicts = isinstance(reply, dict) and bool(reply.get("review"))


def _listen() -> None:
    from src import bus
    bus.on("live", _heard)


_listen()


def _reset_for_tests() -> None:
    from src import code_hot_exit
    code_hot_exit._reset_for_tests()
    _docs.clear()
    _rooms_elsewhere.clear()
    _rooms_told.clear()
    _far_turns.clear()


__all__ = [
    "LIVE_MAX_BYTES", "FLUSH_DELAY_S", "DISK_CHECK_S", "PULL_WAIT_MAX_S", "WORKSTATION",
    "LiveError", "LiveDoc", "Peer", "AgentTurn",
    "apply_json", "to_json", "apply_edits", "diff", "merge3",
    "doc_for", "docs_of", "people_in", "join", "push", "pull", "save", "leave", "flush", "check_disk",
    "agent_turn", "FarAgentTurn", "elsewhere", "tell_rosters", "keep_telling",
    "let_go_of_stale_turns", "ROSTER_EVERY",
]
