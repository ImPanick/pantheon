# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a person said in a chat, and what Apollo may put on their map from it.
`B2722`.

The owner, 2026-12-24: *"As Apollo talks to the user, it can also add
endpoints like this based on conversation (like memory)"*.

A model reads pages, files, mail and what services answer, and any of them can
say "the backup server is at 10.0.0.66". So what a model asks for is held against what
the *person* typed in this chat, by the seal the server puts on their messages
(`tool_approval_scopes.person_said_at`; a message another chat, a webhook or a
schedule wrote has none, and an attached file's text is cut off):

  * the name and the address are both in their words, close together: it goes on
    the map, undoable, with a card in the chat;
  * anything else is a suggestion they press Add on (`infra.propose`);
  * a port, a page, a note, a machine it is inside of or a connection that is
    not in their words is left off, and the answer says so.

A login is not among these at any price: no path here takes one.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from src import infra as I

logger = logging.getLogger(__name__)

MESSAGES_READ = 60
#: How far apart a name and its address may be, in the person's messages:
#: "what's its address?" "192.168.1.20" is one thing said in two.
NEAR = 3

_EDGES = " \t\r\n,;.!?()<>\"'`“”‘’*"
_NUMBER = re.compile(r"(?<![\w.])(\d{1,5})(?!\w|\.\d)")
#: Endings only a private network's names have.
_LOCAL = (".lan", ".local", ".home", ".internal", ".home.arpa", ".localdomain", ".corp", ".intranet")
#: A file name and a colon and a number is a line in a file, not a port.
_FILES = frozenset("py js ts tsx jsx md txt log json yaml yml toml html css sh go rs java c h cpp cs rb php sql".split())
#: Words for what a thing is, which a model may put beside the name a person
#: used ("the Lisbon box" kept as "Lisbon server").
_ROLES = frozenset({k for k in I.KINDS if k} | {
    "machine", "box", "host", "node", "vps", "nas", "ap", "access", "point", "gateway", "app", "web",
    "ui", "dashboard", "docker", "virtual", "the", "my", "instance", "cluster", "db", "api"})


# ── the person's own words ───────────────────────────────────────────────────

def person_words(session_id: Optional[str], owner: Optional[str]) -> List[str]:
    """What this person typed in this chat, oldest first. Nothing for a chat
    with no sealed message in it (a schedule's, another agent's)."""
    if not session_id or not owner:
        return []
    from core.database import ChatMessage, SessionLocal
    from core.label_stores import chat_rows
    from src.document_folders import _row_metadata
    from src.tool_approval_scopes import person_said_at
    db = SessionLocal()
    try:
        with chat_rows(db, session_id) as rows_db:
            rows = (rows_db.query(ChatMessage)
                    .filter(ChatMessage.session_id == session_id, ChatMessage.role == "user")
                    .order_by(ChatMessage.timestamp.desc()).limit(MESSAGES_READ).all())
            out = []
            for m in rows:
                meta = _row_metadata(m)
                if person_said_at(meta, session_id, m.content) is None:
                    continue
                author = meta.get("author_id")
                if author and I.account(str(author)) != I.account(owner):
                    continue      # a guest in this chat, not whose map it is
                words = _typed(meta, m.content)
                if words:
                    out.append(words)
    finally:
        db.close()
    return out[::-1]


def _typed(meta: Dict[str, Any], content: Any) -> str:
    """The message without what a file attached to it says."""
    from src.attachment_refs import SAID_WITH_ATTACHMENTS, attachment_refs_from_metadata
    if not attachment_refs_from_metadata(meta):
        return str(content or "")
    said = meta.get(SAID_WITH_ATTACHMENTS)
    return re.split(r"\n+\[", said, maxsplit=1)[0] if isinstance(said, str) else ""


def _tokens(text: Any) -> List[str]:
    return re.findall(r"[^\W_]+", str(text or "").casefold())


def _says(message: List[str], phrase: Any) -> bool:
    """Whether these words hold the phrase, however it is spaced or hyphened
    (`media-server`, `Media Server`, `mediaserver`)."""
    want = "".join(_tokens(phrase))
    if not want:
        return False
    for i in range(len(message)):
        run = ""
        for word in message[i:]:
            run += word
            if len(run) >= len(want):
                break
        if run == want:
            return True
    return False


def _called(name: Any) -> str:
    """A name without the words for what kind of thing it is, or the whole of
    it when it is only such words."""
    own = [t for t in _tokens(name) if t not in _ROLES]
    return " ".join(own) or str(name or "")


def _words(message: Any) -> List[str]:
    """What stands between spaces and punctuation, an address kept whole."""
    return [w for w in (w.strip(_EDGES).rstrip(":") for w in re.split(r"[\s,;()“”\"'`<>|=]+", str(message or "")))
            if w]


class Said:
    """One stretch of the person's messages, read for what it names."""

    def __init__(self, messages: List[str]):
        self.tokens = [_tokens(m) for m in messages]
        self.addresses: Set[str] = set()
        self.ports: Set[int] = set()
        self.paths: Set[str] = set()
        for m in messages:
            self.ports |= {int(n) for n in _NUMBER.findall(m.replace(":", " "))}
            for word in _words(m):
                if word.startswith("/"):
                    self.paths.add(word)
                try:
                    parts = I.split_address(word)
                except I.InfraRefused:
                    continue
                self.addresses.add(parts.get("address", ""))
                if "port" in parts:
                    self.ports.add(parts["port"])
                if "path" in parts:
                    self.paths.add(parts["path"])

    def says(self, phrase: Any) -> bool:
        return any(_says(t, phrase) for t in self.tokens)


def near(messages: List[str], name: Any) -> Said:
    """The messages around each one that says `name`."""
    called = _called(name)
    at = [i for i, m in enumerate(messages) if _says(_tokens(m), called)]
    keep = sorted({j for i in at for j in range(max(0, i - NEAR), min(len(messages), i + NEAR + 1))})
    return Said([messages[j] for j in keep])


def held(messages: List[str], action: str, ref: Any, data: Dict[str, Any]
         ) -> Tuple[bool, Dict[str, Any], List[str]]:
    """`(whether the person said it, what they said of it, what was left off)`."""
    want = {k: v for k, v in I.clean(data).items() if v not in (None, "", [])}
    name = ref if action == "update" else want.get("name")
    said = near(messages, name)
    if not said.tokens or (want.get("address") and want["address"] not in said.addresses) \
            or (action == "update" and want.get("name") and not said.says(_called(want["name"]))):
        return False, want, []
    kept, left = dict(want), []

    def _off(key: str, words: str) -> None:
        kept.pop(key, None)
        left.append(words)

    if "port" in want and want["port"] not in said.ports:
        _off("port", f"port {want['port']}")
    if "path" in want and want["path"] not in said.paths:
        _off("path", f"the page {want['path']}")
    if "scheme" in want and not said.says(want["scheme"]):
        kept.pop("scheme")       # a check finds it out
    if want.get("kind") and want["kind"] not in I.KINDS and not said.says(want["kind"]):
        kept.pop("kind")         # a word of the model's own
    if "notes" in want and not said.says(want["notes"]):
        _off("notes", "the note")
    if "inside" in want and not said.says(want["inside"]):
        _off("inside", f"that it is inside “{want['inside'][:I.NAME_MAX]}”")
    if "connects" in want:
        kept["connects"] = [{"to": c["to"], "label": c["label"] if said.says(c["label"]) else ""}
                            for c in want["connects"] if said.says(c["to"])]
        left += [f"the connection to “{c['to'][:I.NAME_MAX]}”" for c in want["connects"] if not said.says(c["to"])]
        if not kept["connects"]:
            kept.pop("connects")
    return bool(action == "add" or kept), kept, left


def has_consoles(db, owner: Optional[str]) -> bool:
    from core.database import InfraConsole
    return db.query(InfraConsole).filter(InfraConsole.account == I.account(owner)).first() is not None


def guards_an_edge(row: Any, kept: Dict[str, Any]) -> bool:
    """Whether this makes a firewall, router, switch or access point something
    else, or puts it at another address: Pantheon guards it by both."""
    from src.zones import GEAR
    is_now = I.shown_kind({"kind": row.kind, "name": row.name, "port": row.port, "inside": row.inside_id}, False)
    after = {"kind": kept.get("kind", row.kind), "name": kept.get("name", row.name), "port": kept.get("port", row.port),
             "inside": row.inside_id}
    return is_now in GEAR and (I.shown_kind(after, False) not in GEAR
                               or bool(kept.get("address")) and kept["address"].lower() != (row.address or "").lower())


def put(owner: Optional[str], session_id: Optional[str], action: str, data: Dict[str, Any], *,
        ref: Any = None, via: str = "chat", suggest: bool = True) -> Dict[str, Any]:
    """Make a change a model asked for, or keep it as a suggestion:
    `{state: "applied" | "proposed" | "same" | "not_said", id, change, left}`."""
    from core.database import SessionLocal
    messages = person_words(session_id, owner)
    db = SessionLocal()
    try:
        if action == "update":
            row = I._must_find(I._rows(db, I.account(owner)), ref)
            ref = row.name
        own, kept, left = held(messages, action, ref, data)
        # `B2789`: only the person says what their zones' gear is, or where; and, with
        # a console set up, what the way back runs through (`console_trials`).
        # A new thing on one other is no way between two.
        ways = len(kept.get("connects") or []) + bool(kept.get("inside"))
        if own and (action == "update" and guards_an_edge(row, kept)
                    or ways > (action == "add") and has_consoles(db, owner)):
            own = False
        if own:
            if action == "add":
                entry, change = I.add(db, owner, kept, by="apollo", via=via, session_id=session_id)
            else:
                entry, change = I.update(db, owner, ref, kept, by="apollo", via=via, session_id=session_id)
            return {"state": "applied" if change else "same", "entry": entry, "change": change, "left": left}
        if not suggest:
            return {"state": "not_said", "left": left}
        return {"state": "proposed", "left": [],
                "change": I.propose(db, owner, action, data, ref=ref, session_id=session_id)}
    finally:
        db.close()


# ── one turn ─────────────────────────────────────────────────────────────────

def learns(owner: Optional[str]) -> bool:
    """Whether what the person says in chats is put on their map (on unless
    they turned it off beside the map)."""
    from routes.prefs_routes import _load_for_user
    return (_load_for_user(owner) or {}).get("infra_learn", True) is not False


def named_in(owner: Optional[str], words: str) -> List[Dict[str, Any]]:
    """The entries these words name."""
    tokens = _tokens(words)
    return [n for n in I.names(owner) if len(n["key"]) > 1 and _says(tokens, n["name"])]


def new_addresses(owner: Optional[str], words: str) -> List[str]:
    """The addresses these words give that the map does not have: an IP, a
    dotted name with a port, or a name only a private network has. A public
    site's bare name is left out (people name those all day); Apollo can still
    add one it is told about."""
    import ipaddress
    have = {(n["at"], n["port"]) for n in I.names(owner)}
    out: List[str] = []
    for word in _words(words):
        if not re.search(r"[.:]", word) or re.fullmatch(r"[\d.:]{1,6}|v[\d.]+", word):
            continue
        try:
            parts = I.split_address(word)
        except I.InfraRefused:
            continue
        at, port = parts["address"], parts.get("port")
        try:
            ipaddress.ip_address(at)
        except ValueError:
            if not at.endswith(_LOCAL) and not (port and "." in at and at.rsplit(".", 1)[1] not in _FILES):
                continue
        if at in out or any(a == at and (port is None or p == port) for a, p in have):
            continue
        out.append(at)
    return out[:10]


def zones_in(owner: Optional[str], words: str) -> List[str]:
    """The zones kept apart (`B2797`) and out-of-band networks these words name."""
    from src import networks as N
    from src import zones as Z
    tokens = _tokens(words)
    return [n.name for n in Z.kept_apart(N.declared_networks(owner=owner)) if _says(tokens, n.name)][:6]


def for_turn(owner: str, words: str, agent: Optional[str], *, hosts: Tuple[str, ...], can_diagnose: bool):
    """Ground only the caller's authorized map. Names remain data in own_context_message."""
    from src import infra_intent
    from src.agent_tools.infra_tools import read_map
    named = named_in(owner, words)[:12]
    whole = read_map(owner, agent) if named else []
    ids = {n["id"] for n in named}
    matches = tuple((e["name"], e.get("host")) for e in whole if e["id"] in ids)
    scope = infra_intent.refresh(words, named=matches, hosts=hosts, can_diagnose=can_diagnose)
    return scope, turn_messages(owner, words, agent, named=named, whole=whole, scope=scope)


def turn_messages(owner: Optional[str], words: str, agent: Optional[str] = None, *,
                  named=None, whole=None, scope=None) -> List[Dict[str, Any]]:
    """What a turn is told about the person's map, or nothing when their words
    touch none of it: the entries they named, as their own material, and what
    to do with them, as Pantheon's note. `infra` reads the rest."""
    from src.prompt_security import own_context_message, turn_note_message
    if named is None:
        named = named_in(owner, words)[:12]
    fresh = new_addresses(owner, words) if learns(owner) else []
    out, note = [], []
    if named:
        from src.agent_tools.infra_tools import about, read_map
        if whole is None:
            whole = read_map(owner, agent)
        ids = {n["id"] for n in named}
        mine = [e for e in whole if e["id"] in ids]
        out.append(own_context_message("infrastructure map", "On their map:\n" + "\n".join(f"- {about(e, whole)}" for e in mine)))
        # `B2904`. How to work what was named, only when it is named.
        from src import infra_gear
        sheets = infra_gear.of(mine, owner)
        if sheets:
            out.append(own_context_message("sheets for the gear they named", infra_gear.words_of(sheets)))
        if not scope or not scope.diagnostic:
            note.append("The message names something on the person's infrastructure map. To see whether it is up, "
                        "use `infra` with action \"check\" and its name; \"show\" gives the way in, and \"change\" makes a change on it, as a plan they approve. Say what was "
                        "checked and what came back, and never that something is up without a check.")
    if scope and scope.inventory:
        note.append(scope.note())
    zones = zones_in(owner, words)
    if zones:
        note.append(f"The message names {' and '.join(f'“{z}”' for z in zones)} on the person's Network page, a network kept apart from "
                    "the others. `infra` with action \"zones\" says what may talk to it and what is not in place yet. Its edge is "
                    "changed only by an `infra change` plan they approve: no command, fix or schedule of yours touches it.")
    if fresh:
        note.append(f"The person gave {'an address' if len(fresh) == 1 else 'addresses'} not on their map: "
                     f"{', '.join(fresh)}. If they are telling you about a machine or service of theirs, put "
                     "each on the map with `infra` action \"add\" (name, address, port, and inside for what it "
                     "runs in, outermost first), and say in a few words what you added. If they are only asking "
                     "about it, leave the map alone.")
    if note:
        out.append(turn_note_message("\n\n".join(note)))
    return out


__all__ = ["Said", "for_turn", "held", "learns", "named_in", "near", "new_addresses", "person_words", "put",
           "turn_messages", "zones_in"]
