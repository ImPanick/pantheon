# SPDX-License-Identifier: AGPL-3.0-or-later
"""Each person's infrastructure, by name: machines, what runs inside them, and
the services on them by port. `B2720`.

The owner, 2026-12-24: *"I want users to be able to define their entire
infrastructure inside of the settings.. annotating endpoints, services within
it by Port etc.. so say Proxmox is 10.10.0.10 on port 8006. Inside this
proxmox machine, is Arcane on 10.10.0.12 on port 3552. So the user can be like
'go into proxmox and see that arcane is good'"*. And on those names: *"Dont use my
examples as absolutes..."*. So nothing here knows a product, an address or a
port: any machine, cloud, network gear or service, as deep as it goes.

WHAT AN ENTRY IS. One kind of row, in a tree: a name, an address, a port, what
it runs inside, and optionally a login and a note. A site, a cloud account, a
hypervisor, a virtual machine and a container are each an entry; a service on a
machine's own address is an entry inside it with only a port, and answers at
the machine's address.

THE DRAWING (`B2723`). The owner, the same day: *"Can we also provide a way to
create a network infra map as well? Like a topographic map/layout of the
network?"* It is this same list, drawn: an entry's `kind` (a router, a switch, a
server), what it is connected to (`links`), and where the person put it (`x`,
`y`, which is not a change and has no undo row). What is inside what, and which
network a thing stands in, are read as everywhere else.

WHAT IS NOT HERE, because it is already somewhere (`Law 7`). Which network an
entry is in, and whether that network is trusted: `src/networks.py`, asked by
address. Whether Apollo may get into the machine: `src/hosts.py`, matched by
address. A login: the id of an item in the person's own vault (`src/vault.py`);
nothing sealed is read here, and a login nobody linked is found by the address
the item already carries.

WHAT AN ENTRY GRANTS: nothing. It is a name for an address. An untrusted
network is still never connected to, a run's network scope still holds, a host
is still reached only by whoever `src/hosts.py` says, and a login still asks
the way its owner set it.

WHOSE. One map per account (`workstation_access.account_of`). Another person's
entry is *not found*. An admin sees names, addresses and ports (`everyone`),
and of a login only that one is linked.

HOW IT CHANGES. Every change is a row in `infra_changes` with who made it, by
which door, in which chat, and what it was before and after; `undo` puts it
back. The person's sentence is not kept: people type passwords beside
addresses. A change that did not come
from the person's own words is a row too, `proposed`, which nothing reads until
they press Add (`accept`). `src/infra_words.py` is what decides which it is.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import re
import threading
import time
import uuid
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

ENTRIES_MAX = 300
CHANGES_KEPT = 200
PROPOSALS_MAX = 30
DEPTH_MAX = 32
KIND_MAX = 30
NAME_MAX = 60
NOTES_MAX = 500
PATH_MAX = 200
LINKS_MAX = 64
LABEL_MAX = 40
#: How it is spoken to: a web page, another TCP service, or a UDP one (which
#: cannot say whether it is there). "" is found out by a check.
SCHEMES = ("", "https", "http", "tcp", "udp")
#: What a thing is, for its picture and its row in the drawing. These have a
#: picture; any other word a person uses is kept as they said it. "" is guessed
#: (`shown_kind`).
KINDS = ("", "internet", "cloud", "site", "firewall", "router", "switch", "wifi", "server",
         "hypervisor", "storage", "vm", "container", "database", "service", "computer", "phone",
         "camera", "printer", "power", "device")
#: What a person or Apollo sets. `inside` is a name or an id; the row keeps the id.
FIELDS = ("name", "address", "port", "scheme", "path", "inside", "kind", "notes", "connects")
#: What a change row remembers of an entry, and what an undo puts back.
KEPT = ("id", "name", "address", "port", "scheme", "path", "inside_id", "kind", "links", "login",
        "notes", "source")

#: Addresses an entry is never at: the machine that asks, a link-local
#: neighbour (where cloud metadata answers), and nothing at all.
NEVER_CIDRS = ("127.0.0.0/8", "0.0.0.0/8", "169.254.0.0/16", "224.0.0.0/4",
               "::1/128", "::/128", "fe80::/10", "ff00::/8")

_HOST = re.compile(r"^[a-z0-9_](?:[a-z0-9._-]{0,251}[a-z0-9_])?$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f\u2028\u2029]")


class InfraRefused(ValueError):
    """A sentence for the person or the model, and the status a route answers."""

    def __init__(self, sentence: str, status: int = 400):
        super().__init__(sentence)
        self.sentence = sentence
        self.status = status


def account(owner: Optional[str]) -> str:
    from src.workstation_access import account_of
    return account_of(owner)


# ── what an entry may say ────────────────────────────────────────────────────

def split_address(raw: Any) -> Dict[str, Any]:
    """What a person typed or pasted as an address, in parts: `192.168.1.20`,
    `192.168.1.20:8080`, `https://db.example.com:8443/`, `[fd00::5]:80`. Only the
    parts it named are in the answer."""
    text = str(raw or "").strip()
    if not text:
        return {}
    if len(text) > 2048 or any(c.isspace() for c in text) or _CONTROL.search(text):
        raise InfraRefused(f"“{text[:60]}” is not an address, like 192.168.1.20 or nas.lan.")
    out: Dict[str, Any] = {}
    if "://" in text:
        scheme = text.split("://", 1)[0].lower()
        if scheme not in SCHEMES[1:]:
            raise InfraRefused(f"“{text[:60]}” starts with {scheme}://. Give the address on its own, "
                               "like 192.168.1.20, and the port beside it.")
        out["scheme"] = scheme
    else:
        try:
            # A bare IPv6 address has colons that are not a port.
            return {"address": _clean_host(str(ipaddress.ip_address(text)))}
        except ValueError:
            pass      # a name, or an address with a port: split below
        if re.fullmatch(r"[^/]+/\d{1,3}", text):
            raise InfraRefused(f"“{text[:60]}” is a range. Ranges go in Your networks; an entry here is "
                               "one machine or service.")
        text = "//" + text
    try:
        parts = urlsplit(text)
        port, host = parts.port, parts.hostname
    except ValueError:
        raise InfraRefused(f"“{str(raw)[:60]}” is not an address, like 192.168.1.20 or nas.lan.") from None
    if parts.username is not None or parts.password is not None:
        raise InfraRefused("Leave the user name and password out of the address. A login goes in your "
                           "vault, and the entry links to it.")
    out["address"] = _clean_host(host or "")
    if port is None and out.get("scheme") in ("http", "https"):
        port = 443 if out["scheme"] == "https" else 80      # a pasted link says so
    if port is not None:
        out["port"] = _clean_port(port)
    if parts.path not in ("", "/"):
        out["path"] = _clean_path(parts.path)
    return out


def _clean_host(host: str) -> str:
    text = host.strip().strip("[]").lower().rstrip(".")
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        if text == "localhost" or text.endswith(".localhost"):
            raise InfraRefused("“localhost” is whichever machine is asking. Give the address other "
                               "machines reach it at.") from None
        if not _HOST.match(text) or re.fullmatch(r"[\d.]+", text):
            raise InfraRefused(f"“{host[:60]}” is not an address, like 192.168.1.20 or nas.lan.") from None
        return text
    if never_reached(ip):
        raise InfraRefused(f"{ip} is not an address other machines reach a service at. Give the one "
                           "they do.")
    return str(ip)


def never_reached(ip) -> bool:
    """Whether `ip` (an `ipaddress` address) is one no entry is ever at."""
    mapped = getattr(ip, "ipv4_mapped", None)
    ip = mapped or ip
    return any(ip.version == net.version and ip in net
               for net in (ipaddress.ip_network(c) for c in NEVER_CIDRS))


def _clean_port(raw: Any) -> Optional[int]:
    if raw in (None, ""):
        return None
    if isinstance(raw, str) and raw.strip().isdigit():
        raw = int(raw.strip())
    if isinstance(raw, bool) or not isinstance(raw, int) or not 1 <= raw <= 65535:
        raise InfraRefused(f"“{str(raw)[:20]}” is not a port. A port is one number from 1 to 65535.")
    return raw


def _clean_path(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if not text.startswith("/") or len(text) > PATH_MAX or not re.fullmatch(r"[\x21-\x7e]+", text):
        raise InfraRefused("A page to check starts with / and has no spaces, like /api/health.")
    return text


def _clean_scheme(raw: Any) -> str:
    text = str(raw or "").strip().lower()
    if text not in SCHEMES:
        raise InfraRefused("It is spoken to as https, http, tcp or udp, or leave it to be found out.")
    return text


def _clean_name(raw: Any) -> str:
    text = " ".join(_CONTROL.sub(" ", str(raw or "")).split())
    if not text:
        raise InfraRefused("Give it a name.")
    if len(text) > NAME_MAX:
        raise InfraRefused(f"A name is at most {NAME_MAX} characters.")
    return text


def _clean_notes(raw: Any) -> str:
    text = _CONTROL.sub(" ", str(raw or "")).strip()
    if len(text) > NOTES_MAX:
        raise InfraRefused(f"A note is at most {NOTES_MAX} characters.")
    return text


def clean(data: Dict[str, Any]) -> Dict[str, Any]:
    """The fields `data` names, checked; an address with a port, a scheme or a
    page in it fills those too, unless `data` says otherwise."""
    out: Dict[str, Any] = {}
    if "address" in data:
        parts = split_address(data.get("address"))
        out["address"] = parts.get("address", "")
        for key in ("port", "scheme", "path"):
            if key in parts and data.get(key) in (None, ""):
                out[key] = parts[key]
    if "name" in data:
        out["name"] = _clean_name(data.get("name"))
    if "port" in data and "port" not in out:
        out["port"] = _clean_port(data.get("port"))
    if "scheme" in data and "scheme" not in out:
        out["scheme"] = _clean_scheme(data.get("scheme"))
    if "path" in data and "path" not in out:
        out["path"] = _clean_path(data.get("path"))
    if "notes" in data:
        out["notes"] = _clean_notes(data.get("notes"))
    if "kind" in data:
        out["kind"] = " ".join(_CONTROL.sub(" ", str(data.get("kind") or "")).split()).lower()
        if len(out["kind"]) > KIND_MAX:
            raise InfraRefused(f"What kind of thing it is takes at most {KIND_MAX} characters.")
    if data.get("connects"):
        out["connects"] = _clean_connects(data["connects"])
    if "inside" in data:
        out["inside"] = str(data.get("inside") or "").strip()
    return out


def _clean_connects(raw: Any) -> List[Dict[str, str]]:
    """`["Router", {"to": "Switch", "label": "10G fiber"}]` as `{to, label}`s."""
    items = [raw] if isinstance(raw, (str, dict)) else raw
    if not isinstance(items, list):
        raise InfraRefused("“connects” is a list of names on the map.")
    out = []
    for item in items:
        to, label = (item.get("to"), item.get("label")) if isinstance(item, dict) else (item, "")
        to = str(to or "").strip()
        if to:
            out.append({"to": to, "label": " ".join(_CONTROL.sub(" ", str(label or "")).split())[:LABEL_MAX]})
    return out


# ── the store ────────────────────────────────────────────────────────────────

def _rows(db, acct: str) -> List[Any]:
    from core.database import InfraEntry
    return (db.query(InfraEntry).filter(InfraEntry.account == acct)
            .order_by(InfraEntry.name_key).all())


def key_of(name: Any) -> str:
    return " ".join(str(name or "").casefold().split())


def _find(rows: Iterable[Any], ref: Any) -> Optional[Any]:
    """The row an id or a name means."""
    text = str(ref or "").strip()
    if not text:
        return None
    wanted = key_of(text)
    by_name = None
    for r in rows:
        if r.id == text:
            return r
        if r.name_key == wanted:
            by_name = r
    return by_name


def pick(whole: List[Dict[str, Any]], ref: Any) -> Optional[Dict[str, Any]]:
    """The one thing of `entries` a model or a person means: by its id or name;
    else the only one whose name has every word they used, or the only one that is
    that kind of thing ("the gateway", "the firewall"). Two that fit are none, and
    nothing is changed by this: it only says which thing is meant."""
    key = key_of(ref)
    exact = next((e for e in whole if e["id"] == str(ref) or key_of(e["name"]) == key), None)
    if exact is not None or not key:
        return exact
    words = set(re.findall(r"\w+", key)) - {"the", "my", "our"}
    fits = [e for e in whole if words and words <= set(re.findall(r"\w+", key_of(e["name"])))] \
        or [e for e in whole if len(words) == 1 and e["shown_kind"] in words]
    return fits[0] if len(fits) == 1 else None


def _must_find(rows: List[Any], ref: Any) -> Any:
    row = _find(rows, ref)
    if row is None:
        raise InfraRefused(_not_there(rows, ref), 404)
    return row


def _not_there(rows: List[Any], ref: Any) -> str:
    names = [r.name for r in rows]
    if not names:
        return "Nothing is on the map yet."
    have = ", ".join(f"“{n}”" for n in names[:30]) + (f", and {len(names) - 30} more" if len(names) > 30 else "")
    return f"Nothing on the map is called “{str(ref or '')[:NAME_MAX]}”. It has {have}."


def _chain(rows_by_id: Dict[str, Any], row: Any) -> List[Any]:
    """What `row` runs inside, nearest first. A damaged loop ends."""
    out, seen = [], {row.id}
    at = rows_by_id.get(row.inside_id or "")
    while at is not None and at.id not in seen:
        out.append(at)
        seen.add(at.id)
        at = rows_by_id.get(at.inside_id or "")
    return out


def _within(rows: List[Any], row: Any) -> List[Any]:
    """Everything inside `row`, at any depth, nearest first."""
    out, front, seen = [], [row.id], {row.id}
    while front:
        front_next = []
        for r in rows:
            if r.inside_id in front and r.id not in seen:
                out.append(r)
                seen.add(r.id)
                front_next.append(r.id)
        front = front_next
    return out


def _place(rows: List[Any], data: Dict[str, Any], row: Optional[Any]) -> Optional[str]:
    """The id `data["inside"]` means, refusing itself, a loop and a pile."""
    ref = data.get("inside") or ""
    if not ref:
        return None
    parent = _find(rows, ref)
    if parent is None:
        raise InfraRefused(f"It can't go inside “{str(ref)[:NAME_MAX]}”: nothing on the map is called "
                           "that. Add that first.", 404)
    by_id = {r.id: r for r in rows}
    chain = [parent] + _chain(by_id, parent)
    if row is not None and any(r.id == row.id for r in chain):
        raise InfraRefused(f"“{row.name}” can't go inside “{parent.name}”: “{parent.name}” is "
                           + ("the same entry." if parent.id == row.id else f"already inside “{row.name}”."))
    if len(chain) >= DEPTH_MAX:
        raise InfraRefused(f"That is more than {DEPTH_MAX} things inside each other.")
    return parent.id


def _links(row: Any) -> List[Dict[str, str]]:
    return [{"to": str(v.get("to") or ""), "label": str(v.get("label") or "")}
            for v in _decoded(row.links) if v.get("to")]


def _connect(rows: List[Any], row: Any, wanted: List[Dict[str, str]]) -> None:
    """Join `row` to each of `wanted`, once per pair: a pair already joined
    from the other end is joined (`connect` relabels it there)."""
    mine = [k for k in _links(row) if any(r.id == k["to"] for r in rows)]
    for w in wanted:
        other = _find(rows, w["to"])
        if other is None:
            raise InfraRefused(f"It can't be connected to “{w['to'][:NAME_MAX]}”: nothing on the map is "
                               "called that. Add that first.", 404)
        if other.id == row.id:
            raise InfraRefused(f"“{row.name}” can't be connected to itself.")
        if any(k["to"] == row.id for k in _links(other)):
            continue
        here = next((k for k in mine if k["to"] == other.id), None)
        if here is None:
            mine.append({"to": other.id, "label": w["label"]})
        elif w["label"]:
            here["label"] = w["label"]
    if len(mine) > LINKS_MAX:
        raise InfraRefused(f"One thing connects to at most {LINKS_MAX} others.")
    row.links = json.dumps(mine)


def _unsee(rows: List[Any], row: Any, before: Dict[str, Any]) -> None:
    """What a check found was found at an address: forget it where that moved,
    for what takes its address from this too."""
    moved = row.address != before["address"] or (not row.address and row.inside_id != before["inside_id"])
    if moved or any(getattr(row, k) != before[k] for k in ("port", "scheme", "path")):
        row.seen = None
    if moved:
        by_id = {r.id: r for r in rows}
        for r in _within(rows, row):
            if not r.address and next((c for c in _chain(by_id, r) if c.address or c is row), None) is row:
                r.seen = None


def _snapshot(row: Any) -> Dict[str, Any]:
    return {k: getattr(row, k) for k in KEPT}


# ── changes ──────────────────────────────────────────────────────────────────

def _record(db, acct: str, action: str, name: str, *, before: List[Dict[str, Any]],
            after: List[Dict[str, Any]], by: str, via: str, state: str = "applied",
            session_id: Optional[str] = None) -> Any:
    from core.database import InfraChange
    row = InfraChange(id=uuid.uuid4().hex, account=acct, action=action, name=name,
                      before=json.dumps(before), after=json.dumps(after), by=by, via=via, state=state,
                      session_id=session_id or None)
    db.add(row)
    db.flush()
    old = (db.query(InfraChange.id)
           .filter(InfraChange.account == acct, InfraChange.state != "proposed")
           .order_by(InfraChange.created_at.desc(), InfraChange.id).offset(CHANGES_KEPT).all())
    if old:
        (db.query(InfraChange).filter(InfraChange.id.in_([i for (i,) in old]))
         .delete(synchronize_session=False))
    return row


def _saved(db, owner: Optional[str]) -> None:
    """Commit, and let the next turn read the new map."""
    from sqlalchemy.exc import IntegrityError
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise InfraRefused("Something with that name was added a moment ago.", 409) from None
    forget(owner)


def add(db, owner: Optional[str], data: Dict[str, Any], *, by: str = "you", via: str = "settings",
        session_id: Optional[str] = None) -> Tuple[str, str]:
    """Put an entry on the map; `(its id, the change's id)`."""
    from core.database import InfraEntry
    acct = account(owner)
    rows = _rows(db, acct)
    want = clean({"name": "", **data})
    if len(rows) >= ENTRIES_MAX:
        raise InfraRefused(f"A map holds at most {ENTRIES_MAX} entries.")
    there = _find(rows, want["name"])
    if there is not None:
        raise InfraRefused(f"“{there.name}” is already on the map. Change it, or give this one another "
                           "name.", 409)
    row = InfraEntry(id=uuid.uuid4().hex, account=acct, name=want["name"], name_key=key_of(want["name"]),
                     address=want.get("address", ""), port=want.get("port"),
                     scheme=want.get("scheme", ""), path=want.get("path", ""),
                     inside_id=_place(rows, want, None),
                     kind=want.get("kind", ""), links="[]", login="", notes=want.get("notes", ""), source=via)
    _connect(rows, row, want.get("connects") or [])
    db.add(row)
    change = _record(db, acct, "add", row.name, before=[], after=[_snapshot(row)], by=by, via=via,
                     session_id=session_id)
    ids = (row.id, change.id)
    _saved(db, owner)
    logger.info("infra: %s added an entry (%s, by %s)", acct, via, by)
    return ids


def update(db, owner: Optional[str], ref: Any, data: Dict[str, Any], *, by: str = "you",
           via: str = "settings", session_id: Optional[str] = None) -> Tuple[str, Optional[str]]:
    """Change the fields `data` names; `(the entry's id, the change's id)`,
    the change None when nothing was different."""
    acct = account(owner)
    rows = _rows(db, acct)
    row = _must_find(rows, ref)
    want = clean(data)
    before = _snapshot(row)
    if "name" in want:
        other = _find(rows, want["name"])
        if other is not None and other.id != row.id:
            raise InfraRefused(f"“{other.name}” is already on the map. Give this one another name.", 409)
        row.name, row.name_key = want["name"], key_of(want["name"])
    for key in ("address", "port", "scheme", "path", "kind", "notes"):
        if key in want:
            setattr(row, key, want[key])
    if want.get("connects"):
        _connect(rows, row, want["connects"])
    if "inside" in want:
        row.inside_id = _place(rows, want, row)
    after = _snapshot(row)
    if after == before:
        return row.id, None
    if by == "apollo" and any(after.get(k) != before.get(k) for k in ("address", "port", "scheme", "inside_id")):
        _keeps_its_keys(db, acct, [row, *_within(rows, row)], row.name)
    _unsee(rows, row, before)
    change = _record(db, acct, "update", row.name, before=[before], after=[after], by=by, via=via,
                     session_id=session_id)
    ids, now_at = (row.id, change.id), row.address if row.address != before.get("address") else ""
    _saved(db, owner)
    if now_at:
        from src import zones
        zones.settle(owner, ids[0], now_at)         # `B2797`
    return ids


def _keeps_its_keys(db, acct: str, moved: List[Any], name: str) -> None:
    """A login names the addresses it is for, and stays behind when a thing
    moves. A key may name none, so where it goes is the person's to say."""
    from core.database import VaultItem
    linked = [r.login for r in moved if r.login]
    items = db.query(VaultItem).filter(VaultItem.account == acct, VaultItem.id.in_(linked)).all() if linked else []
    key = next((i for i in items if i.kind != "login" and not _origins(i)), None)
    if key is not None:
        db.rollback()
        raise InfraRefused(f"“{name}” is signed in to with the key “{key.label}”, which would go to the new address. The "
                           "person changes it themselves on the Network page.", 409)


def remove(db, owner: Optional[str], ref: Any, *, by: str = "you", via: str = "settings",
           session_id: Optional[str] = None, with_inside: bool = True) -> Tuple[List[str], str]:
    """Take an entry off, and what is inside it, as one change; `(the names,
    the change's id)`. `with_inside` False refuses instead when there is any."""
    acct = account(owner)
    rows = _rows(db, acct)
    row = _must_find(rows, ref)
    inside = _within(rows, row)
    if inside and not with_inside:
        names = ", ".join(f"“{r.name}”" for r in inside[:10])
        raise InfraRefused(f"“{row.name}” has {names} inside it. Move or remove those first, or the "
                           "person removes it whole in Settings → My infrastructure.", 409)
    gone = [row] + inside
    names = [r.name for r in gone]
    change = _record(db, acct, "remove", row.name, before=[_snapshot(r) for r in gone], after=[],
                     by=by, via=via, session_id=session_id)
    change_id = change.id
    for r in gone:
        db.delete(r)
    _saved(db, owner)
    logger.info("infra: %s removed %d entr(ies) (%s, by %s)", acct, len(names), via, by)
    return names, change_id


def connect(db, owner: Optional[str], ref: Any, other_ref: Any, label: str = "", *,
            via: str = "map") -> Optional[str]:
    """Draw the line between two entries, or name the one there; the change's id."""
    rows = _rows(db, account(owner))
    a, b = _must_find(rows, ref), _must_find(rows, other_ref)
    if any(k["to"] == a.id for k in _links(b)):
        a, b = b, a
    return update(db, owner, a.id, {"connects": [{"to": b.id, "label": label}]}, via=via)[1]


def disconnect(db, owner: Optional[str], ref: Any, other_ref: Any) -> str:
    """Take the line between two entries off, whichever end it was drawn from."""
    acct = account(owner)
    rows = _rows(db, acct)
    a, b = _must_find(rows, ref), _must_find(rows, other_ref)
    for row, other in ((a, b), (b, a)):
        links = _links(row)
        kept = [k for k in links if k["to"] != other.id]
        if len(kept) != len(links):
            before = _snapshot(row)
            row.links = json.dumps(kept)
            change = _record(db, acct, "update", row.name, before=[before], after=[_snapshot(row)],
                             by="you", via="map")
            change_id = change.id
            _saved(db, owner)
            return change_id
    raise InfraRefused(f"“{a.name}” and “{b.name}” are not connected.", 404)


def place(db, owner: Optional[str], positions: Any) -> int:
    """Keep where things were put in the drawing: `{id: [x, y]}`, or null to
    let the drawing place it. Not a change to the map: nothing to undo, and
    nothing an agent reads."""
    if not isinstance(positions, dict) or len(positions) > ENTRIES_MAX:
        raise InfraRefused("Positions are {id: [x, y]}.")
    rows = {r.id: r for r in _rows(db, account(owner))}
    n = 0
    for entry_id, at in positions.items():
        row = rows.get(str(entry_id))
        if row is None:
            continue
        if at is None:
            row.x = row.y = None
        else:
            ok = (isinstance(at, list) and len(at) == 2
                  and all(isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) <= 100_000
                          for v in at))
            if not ok:
                raise InfraRefused("Positions are {id: [x, y]}.")
            row.x, row.y = float(at[0]), float(at[1])
        n += 1
    db.commit()
    return n


def set_login(db, owner: Optional[str], ref: Any, item_id: str) -> str:
    """Link an item of the person's own vault, or "" to unlink. A person's
    press only: the routes ask, and no tool calls this."""
    from src import vault as V
    acct = account(owner)
    row = _must_find(_rows(db, acct), ref)
    if item_id and item_id not in {r.id for r in V._rows(db, acct)}:
        raise InfraRefused("That login is not in your vault.", 404)
    before = _snapshot(row)
    row.login = item_id or ""
    after = _snapshot(row)
    if after != before:
        _record(db, acct, "update", row.name, before=[before], after=[after], by="you", via="settings")
    entry_id = row.id
    _saved(db, owner)
    return entry_id


# ── undo, and what waits for a yes ───────────────────────────────────────────

def _change(db, acct: str, change_id: Any) -> Any:
    from core.database import InfraChange
    row = (db.query(InfraChange)
           .filter(InfraChange.account == acct, InfraChange.id == str(change_id or "")).first())
    if row is None:
        raise InfraRefused("That change is not there any more.", 404)
    return row


def _decoded(text: Any) -> List[Dict[str, Any]]:
    try:
        value = json.loads(text or "[]")
    except (TypeError, ValueError):
        return []
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def undo(db, owner: Optional[str], change_id: Any) -> str:
    """Put the map back to before this change; the sentence that says so.
    Refused when what it changed has changed since: an undo never throws away
    something newer."""
    from core.database import InfraEntry
    acct = account(owner)
    change = _change(db, acct, change_id)
    if change.state == "undone":
        raise InfraRefused("That was undone already.", 409)
    if change.state != "applied":
        raise InfraRefused("That was never put on the map, so there is nothing to undo.", 409)
    rows = _rows(db, acct)
    by_id = {r.id: r for r in rows}
    before, after = _decoded(change.before), _decoded(change.after)
    since = f"“{change.name}” has changed since, so this can't be undone. Change it in the list instead."
    if change.action == "add":
        row = by_id.get(after[0]["id"]) if after else None
        if row is None or _snapshot(row) != after[0]:
            raise InfraRefused(since, 409)
        inside = _within(rows, row)
        if inside:
            raise InfraRefused(f"“{inside[0].name}” is inside “{row.name}” now. Move or remove it first.", 409)
        db.delete(row)
        said = f"Took “{change.name}” off the map again."
    elif change.action == "update":
        row = by_id.get(after[0]["id"]) if after and before else None
        changed = [k for k in KEPT if before and after and before[0].get(k) != after[0].get(k)]
        if row is None or any(getattr(row, k) != after[0].get(k) for k in changed):
            raise InfraRefused(since, 409)
        for k in changed:
            setattr(row, k, before[0].get(k))
        if row.inside_id and (row.inside_id not in by_id
                              or row in _chain(by_id, by_id[row.inside_id]) or row.inside_id == row.id):
            db.rollback()
            raise InfraRefused(since, 409)
        clash = _find([r for r in rows if r.id != row.id], row.name)
        if clash is not None:
            db.rollback()
            raise InfraRefused(f"Something else is called “{clash.name}” now, so this can't be undone.", 409)
        row.name_key = key_of(row.name)
        _unsee(rows, row, after[0])
        said = f"Put “{before[0]['name']}” back the way it was."
    else:
        if len(rows) + len(before) > ENTRIES_MAX:
            raise InfraRefused(f"A map holds at most {ENTRIES_MAX} entries.", 409)
        for snap in before:
            clash = _find(rows, snap.get("name"))
            if clash is not None or snap.get("id") in by_id:
                raise InfraRefused(f"Something else is called “{snap.get('name')}” now, so this can't be "
                                   "undone.", 409)
        coming = {s["id"] for s in before}
        for snap in before:
            values = {k: snap.get(k) for k in KEPT}
            if values["inside_id"] not in coming and values["inside_id"] not in by_id:
                values["inside_id"] = None      # what it was inside is gone, so it is at the top
            db.add(InfraEntry(account=acct, name_key=key_of(values["name"]), **values))
        said = f"Put “{change.name}” back" + (f", with {len(before) - 1} inside it." if len(before) > 1 else ".")
    change.state = "undone"
    _saved(db, owner)
    return said


def propose(db, owner: Optional[str], action: str, data: Dict[str, Any], *, ref: Any = None,
            session_id: Optional[str] = None) -> str:
    """Keep a change that did not come from the person's own words, for them
    to add or dismiss. Nothing reads it until then. The change's id; the same
    suggestion twice is one."""
    from core.database import InfraChange
    acct = account(owner)
    rows = _rows(db, acct)
    want = {k: v for k, v in clean(data).items() if v not in (None, "")}
    before: List[Dict[str, Any]] = []
    if action == "update":
        row = _must_find(rows, ref)
        before = [{"id": row.id, "name": row.name}]
        name = row.name
    else:
        action, name = "add", want.get("name") or ""
        if not name:
            raise InfraRefused("Give it a name.")
        there = _find(rows, name)
        if there is not None:
            raise InfraRefused(f"“{there.name}” is already on the map.", 409)
    waiting = (db.query(InfraChange)
               .filter(InfraChange.account == acct, InfraChange.state == "proposed").all())
    after = json.dumps([want])
    for w in waiting:
        if w.action == action and key_of(w.name) == key_of(name) and w.after == after:
            return w.id
    if len(waiting) >= PROPOSALS_MAX:
        raise InfraRefused(f"{PROPOSALS_MAX} suggestions are waiting already. The person answers them in "
                           "Settings → My infrastructure.", 409)
    row = _record(db, acct, action, name, before=before, after=[want], by="apollo", via="suggestion",
                  state="proposed", session_id=session_id)
    change_id = row.id
    db.commit()
    return change_id


def accept(db, owner: Optional[str], change_id: Any) -> str:
    """The person pressed Add on a suggestion: it is made as theirs."""
    acct = account(owner)
    change = _change(db, acct, change_id)
    if change.state != "proposed":
        raise InfraRefused("That suggestion was answered already.", 409)
    data = (_decoded(change.after) or [{}])[0]
    before, name, action = _decoded(change.before), change.name, change.action
    change.state = "accepted"
    db.flush()
    try:
        if action == "update":
            update(db, owner, before[0]["id"] if before else name, data, via="suggestion")
        else:
            add(db, owner, data, via="suggestion")
    except InfraRefused:
        db.rollback()
        raise
    return f"Added “{name}”." if action == "add" else f"Changed “{name}”."


def dismiss(db, owner: Optional[str], change_id: Any) -> str:
    acct = account(owner)
    change = _change(db, acct, change_id)
    if change.state != "proposed":
        raise InfraRefused("That suggestion was answered already.", 409)
    change.state = "dismissed"
    name = change.name
    db.commit()
    return f"Left “{name}” off the map."


# ── reading ──────────────────────────────────────────────────────────────────

def _origins(item: Any) -> List[Tuple[str, int, str]]:
    out = []
    for raw in _json_list(item.addresses):
        try:
            parts = urlsplit(raw)
            out.append(((parts.hostname or "").lower(), parts.port or (443 if parts.scheme == "https" else 80),
                        parts.scheme))
        except ValueError:
            continue
    return out


def _named_as(entry: Dict[str, Any], item: Any) -> str:
    """How `item` says this entry's address is spoken to (`https` before `http`),
    or "" when it does not name it so. A login kept for an https address is never
    one for the same port in the clear, whatever answered there last."""
    schemes = {s for host, port, s in _origins(item) if (host, port) == (entry["at"], entry["port"])}
    if entry.get("scheme") in ("http", "https"):
        schemes &= {entry["scheme"]}
    return "https" if "https" in schemes else "http" if "http" in schemes else ""


def _json_list(raw: Any) -> List[str]:
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [str(v) for v in value] if isinstance(value, list) else []


def _host_address(host: Dict[str, Any]) -> str:
    """The machine a host entry is at, whatever its way in calls the address:
    `http://10.0.0.5:7010` for a network agent, `10.0.0.5` for SSH."""
    try:
        return split_address(host.get("address")).get("address", "")
    except InfraRefused:
        return ""


def _way_of(host: Dict[str, Any]) -> List[str]:
    """`[address, digest]` of how a host is reached: another port, key, account or
    machine under the same name is another way."""
    options = host.get("options") or {}
    way = [host.get("id"), host.get("backend"), *(options.get(k) for k in ("port", "host_key", "login", "change_login", "serial"))]
    return [_host_address(host), hashlib.sha256(json.dumps(way).encode()).hexdigest()[:24]]


def host_at(hosts: Iterable[Dict[str, Any]], address: str) -> Optional[Dict[str, Any]]:
    """The host (from `hosts.list_hosts`) that is the machine at `address`: by
    the address it is reached at, or a telemetry name it answers to."""
    if not address:
        return None
    from src.hosts import _instance_names
    for h in hosts:
        if h.get("local"):
            continue
        if _host_address(h) == address or address in {n for i in h.get("instances") or []
                                                      for n in _instance_names(i)}:
            return h
    return None


def hosts_for(owner: Optional[str], *, admin: bool) -> List[Dict[str, Any]]:
    """The hosts this person's agent may ask (`src/hosts.py` decides), or none."""
    from src import hosts as H
    try:
        return H.list_hosts(owner, admin=admin, include_disabled=False) if H.may_use(owner) else []
    except Exception:  # noqa: BLE001 — a host list unread is no way in, never a broken map
        logger.debug("hosts unreadable for a map", exc_info=True)
        return []


#: Words for a role, never a product's name.
_KIND_WORDS = (
    ("firewall", ("firewall",)),
    ("router", ("router", "gateway")),
    ("switch", ("switch",)),
    ("wifi", ("wifi", "wi-fi", "access point")),
    ("storage", ("nas", "san", "storage")),
    ("internet", ("internet", "isp", "modem", "wan")),
    ("cloud", ("cloud",)),
    ("site", ("site", "office", "home", "rack", "datacenter", "data center")),
    ("hypervisor", ("hypervisor",)),
    ("vm", ("vm", "virtual machine")),
    ("container", ("container",)),
    ("database", ("database", "db")),
    ("printer", ("printer",)),
    ("camera", ("camera",)),
    ("power", ("ups", "pdu")),
    ("server", ("server", "host", "node")),
)


def shown_kind(entry: Dict[str, Any], has_inside: bool) -> str:
    """What to draw it as: what the person said, else a word in its name, else
    by where it stands."""
    if entry.get("kind"):
        return entry["kind"]
    words = f" {re.sub(r'[^a-z0-9-]+', ' ', key_of(entry.get('name')))} "
    for kind, said in _KIND_WORDS:
        if any(f" {w} " in words for w in said):
            return kind
    if has_inside:
        return "server"
    return "service" if entry.get("inside") or entry.get("port") else "device"


def web_scheme(entry: Dict[str, Any]) -> str:
    """How its page opens: what the person set, else what the last check
    found, else a guess until the first check: ports that end in 443 are
    https's by custom."""
    said = entry.get("scheme") or (entry.get("login") or {}).get("scheme") or ((entry.get("seen") or {}).get("scheme") or "")
    if said:
        return said
    return "https" if str(entry.get("port") or "").endswith("443") else "http"


def url_of(entry: Dict[str, Any]) -> str:
    """Where its page is, or "" for one with no port or no page."""
    scheme = web_scheme(entry)
    if not entry.get("at") or not entry.get("port") or scheme in ("tcp", "udp"):
        return ""
    host = f"[{entry['at']}]" if ":" in entry["at"] else entry["at"]
    usual = (scheme, entry["port"]) in (("https", 443), ("http", 80))
    return f"{scheme}://{host}" + ("" if usual else f":{entry['port']}")


def entries(db, owner: Optional[str], *, admin: bool = False, agent: Optional[str] = None,
            for_agent: bool = False, login_ids: bool = False) -> List[Dict[str, Any]]:
    """The whole map as the person (or, `for_agent`, their agent) reads it,
    each entry with what the other three say about its address: the network it
    is in, the host that is that machine, the login for it. An agent is told a
    login's name only when the login is granted to it, and is never given its
    id (`login_ids` is for the code that signs in with it, `src/infra_plan.py`)."""
    from src import hosts as H
    from src import networks as N
    from src import vault as V
    from src import zones
    acct = account(owner)
    rows = _rows(db, acct)
    by_id = {r.id: r for r in rows}
    nets = N.declared_networks(owner=owner)
    net_logins = _network_logins(owner)
    items = V._rows(db, acct)
    usable = {i.id: i for i in items if not for_agent or V.may_use(i, agent)}
    hosts = hosts_for(owner, admin=admin)
    may_change = {h["name"]: H.may_change(h, owner, admin=admin) for h in hosts}
    parents = {r.inside_id for r in rows if r.inside_id}
    joined: Dict[str, List[Dict[str, str]]] = {}
    for r in rows:
        for k in _links(r):
            if k["to"] in by_id:
                joined.setdefault(r.id, []).append({**k, "name": by_id[k["to"]].name})
                joined.setdefault(k["to"], []).append({"to": r.id, "label": k["label"], "name": r.name})
    out = []
    for r in rows:
        chain = _chain(by_id, r)
        at = r.address or next((c.address for c in chain if c.address), "")
        e: Dict[str, Any] = {
            "id": r.id, "name": r.name, "address": r.address or "", "port": r.port,
            "scheme": r.scheme or "", "path": r.path or "", "notes": r.notes or "",
            "inside": r.inside_id if r.inside_id in by_id else None,
            "inside_names": [c.name for c in chain], "at": at, "source": r.source or "settings",
            "seen": _seen(r.seen), "kind": r.kind or "", "links": joined.get(r.id, []),
            "x": r.x, "y": r.y,
        }
        e["shown_kind"] = shown_kind(e, r.id in parents)
        net = zones.of(at, nets, r.id)
        e["network"] = {"name": net.name, "trust": net.trust, "apart": net.apart, "closed": net.closed} if net else None
        # `B2788`. Drawn in a zone its address is not in yet.
        want = next((n.name for n in nets if r.id in n.things), None)
        e["drawn"] = want if want and at and not (net and net.name == want) else None
        host = host_at(hosts, at)
        e["host"] = host["name"] if host else None
        e["host_changes"] = bool(host) and may_change[host["name"]]
        e["host_sudo"] = bool(host) and host.get("backend") in ("ssh", "tailscale")     # an account made for this, and not root
        e["host_root"] = bool(host) and (host.get("options") or {}).get("any_root") is True
        e["login"], e["login_missing"] = _login_for(e, r, items, usable, net, net_logins), False
        if r.login and r.login not in {i.id for i in items}:
            e["login_missing"] = True
        if login_ids:       # for the code that seals a plan: which host, and what is proven of it there
            e["host_way"] = _way_of(host) if host else None
        if for_agent:
            if e["login"] and not login_ids:
                e["login"].pop("id", None)
            e.pop("login_missing")
        e["url"] = url_of(e)
        out.append(e)
    from src import consoles
    for entry_id, console in consoles.listing(db, owner, out).items():       # `B2794`
        next(e for e in out if e["id"] == entry_id)["console"] = console
    from src import command_lines
    for entry_id, cli in command_lines.listing(db, owner, out).items():       # `B2911`
        next(e for e in out if e["id"] == entry_id)["cli"] = cli
    return out


def _network_logins(owner: Optional[str]) -> Dict[str, str]:
    """`{network: vault item id}` for the person's own networks."""
    from src.person_networks import for_run
    return {str(n.get("name") or ""): str(n.get("login") or "") for n in for_run(owner)}


def _login_for(entry: Dict[str, Any], row: Any, items: List[Any], usable: Dict[str, Any], net: Any,
               net_logins: Dict[str, str]) -> Optional[Dict[str, Any]]:
    """The login for an entry: the one linked to it; else one whose own
    address is this one; else its network's. `how` says which."""
    if row.login:
        item = usable.get(row.login)
        if not item:
            return None
        named = _named_as(entry, item)
        return {"id": item.id, "label": item.label, "how": "linked", "here": bool(named) or not _origins(item) and item.kind != "login",
                **({"scheme": named} if named else {})}
    if entry["at"] and entry["port"]:
        for item in items:
            named = _named_as(entry, item) if item.id in usable else ""
            if named:
                return {"id": item.id, "label": item.label, "how": "address", "here": True, "scheme": named}
    item = usable.get(net_logins.get(net.name, "")) if net is not None and net.person else None
    if item is None:
        return None
    named = _named_as(entry, item)
    return {"id": item.id, "label": item.label, "how": "network", "here": bool(named), **({"scheme": named} if named else {})}


def _seen(raw: Any) -> Optional[Dict[str, Any]]:
    try:
        value = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def note_seen(db, owner: Optional[str], found: Dict[str, Dict[str, Any]]) -> None:
    """Keep what a check found, `{entry id: {state, said, scheme, at, from}}`,
    so the list can show it. An observation, not a change: no undo, no row."""
    acct = account(owner)
    for r in _rows(db, acct):
        if r.id in found:
            r.seen = json.dumps(found[r.id])
    db.commit()
    forget(owner)


def _public_change(row: Any) -> Dict[str, Any]:
    before, after = _decoded(row.before), _decoded(row.after)
    login = [bool((s[0].get("login") if s else "") or "") for s in (before, after)]
    show = lambda s: {k: v for k, v in s.items() if k in FIELDS and v not in (None, "", [])}  # noqa: E731
    return {"id": row.id, "action": row.action, "name": row.name, "by": row.by, "via": row.via,
            "state": row.state, "session_id": row.session_id,
            "before": show(before[0]) if before else None, "after": show(after[0]) if after else None,
            "login_changed": row.action == "update" and bool(before and after)
            and before[0].get("login") != after[0].get("login"),
            "links_changed": row.action == "update" and bool(before and after)
            and before[0].get("links") != after[0].get("links"),
            "login_linked": login[1], "more": max(0, len(before) - 1) if row.action == "remove" else 0,
            "at": row.created_at.isoformat() + "Z" if row.created_at else None}


def changes(db, owner: Optional[str], *, state: Optional[str] = None, limit: int = 30) -> List[Dict[str, Any]]:
    """The newest first: what was changed, or with `state="proposed"` what
    waits for a yes."""
    from core.database import InfraChange
    q = db.query(InfraChange).filter(InfraChange.account == account(owner))
    q = q.filter(InfraChange.state == state) if state else q.filter(InfraChange.state.in_(("applied", "undone")))
    return [_public_change(r) for r in q.order_by(InfraChange.created_at.desc(), InfraChange.id)
            .limit(max(1, min(int(limit), CHANGES_KEPT))).all()]


def last_change(db, owner: Optional[str], *, session_id: Optional[str]) -> Optional[str]:
    """The newest change Apollo made in this chat that is still in force."""
    from core.database import InfraChange
    row = (db.query(InfraChange.id)
           .filter(InfraChange.account == account(owner), InfraChange.state == "applied",
                   InfraChange.by == "apollo", InfraChange.session_id == str(session_id or ""))
           .order_by(InfraChange.created_at.desc(), InfraChange.id).first())
    return row[0] if row else None


def everyone(db, people: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """An admin's view (`D-2026-10-25-04` §5's omni-sight): every person's
    entries, and of a login only that one is linked. The item's id is dropped
    here, before any route, and notes stay the person's."""
    from core.database import InfraEntry
    names = {account(u): u for u in (people or [])}
    per: Dict[str, List[Any]] = {}
    for r in db.query(InfraEntry).order_by(InfraEntry.account, InfraEntry.name_key).all():
        per.setdefault(r.account, []).append(r)
    out = []
    for acct, rows in per.items():
        by_id = {r.id: r for r in rows}
        shown = []
        for r in rows:
            chain = _chain(by_id, r)
            shown.append({"name": r.name, "port": r.port, "login_linked": bool(r.login),
                          "at": r.address or next((c.address for c in chain if c.address), ""),
                          "inside": chain[0].name if chain else None})
        out.append({"account": acct, "person": names.get(acct, ""), "entries": shown})
    return out


# ── the names, for a turn ────────────────────────────────────────────────────

# A turn reads the names on every message, so they are kept in memory and
# dropped on a save; the TTL covers a save made by another copy.
_CACHE_TTL = 30.0
_cache: Dict[str, tuple] = {}
_cache_lock = threading.Lock()


def names(owner: Optional[str]) -> List[Dict[str, Any]]:
    """`[{id, name, key, at, port}]` for every entry, kept briefly."""
    if not owner:
        return []
    acct = account(owner)
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(acct)
        if hit and now - hit[0] < _CACHE_TTL:
            return list(hit[1])
    from core.database import SessionLocal
    db = SessionLocal()
    try:
        rows = _rows(db, acct)
        by_id = {r.id: r for r in rows}
        got = [{"id": r.id, "name": r.name, "key": r.name_key, "port": r.port,
                "at": r.address or next((c.address for c in _chain(by_id, r) if c.address), "")}
               for r in rows]
    except Exception as e:  # noqa: BLE001 — a map unread is no map, said once
        logger.warning("infra: the map for %s could not be read: %s", acct, e)
        got = []
    finally:
        db.close()
    with _cache_lock:
        _cache[acct] = (now, got)
    return list(got)


def forget(owner: Optional[str] = None) -> None:
    with _cache_lock:
        if owner is None:
            _cache.clear()
        else:
            _cache.pop(account(owner), None)
