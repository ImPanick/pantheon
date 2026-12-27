# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a thing on the map is, how its maker's API takes a login, and the sheet that
says how to work it. `B2904`.

The owner, 2026-12-25: *"Give Apollo ALL of the tools and skills necessary for full
DcOps/NetOps"*, and on 2026-12-24: *"Dont use my examples as absolutes"*. Every maker
signs in its own way, names its paths its own way, and has one step everybody forgets
(OPNsense's *apply*, a switch's *save*). A model that guesses gets a 401, or worse. So:

  * **What it is** comes from the person's own words on the map ("OPNsense 26.1") or
    the title its page showed at the last check, held against the words each sheet says
    it `fits`. A sheet is a skill like any other: Pantheon ships some, and a person
    writes or changes one for gear nobody here has heard of.
  * **Its sheet** goes to the model when the thing is named, and never before: no
    prompt carries fifty makers' manuals (`skills.skill_gate`, `fits`).
  * **How it signs in** is worked out here (`SIGN_INS`), so nobody has to say it: the
    header a key goes in, or the one request that turns a name and a password into a
    session, and the one that ends it. Whatever a request says for itself still wins.
  * **What only looks** (`only_looks`): some makers want a POST even for a list, and
    some delete, commit or reboot on a GET. For those the shape that only asks is held
    here, from their documents; for the rest a GET whose words do something is a change
    too, and asks.

What a thing does with a request is decided by the sheets Pantheon ships, not by one
somebody edited or switched off: those only change what the model reads.

A login's values are never here: this file says where they go, in the same `{user}` and
`{secret}` a request uses, and `src/infra_request.py` puts them in as it sends.
"""

from __future__ import annotations

import json
import logging
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple, Union
from urllib.parse import parse_qsl, unquote, urlsplit

logger = logging.getLogger(__name__)

SHEETS_MOST = 2


# ── which sheet ──────────────────────────────────────────────────────────────

def _words(text: Any) -> str:
    return " " + " ".join(re.findall(r"[a-z0-9]+", str(text or "").casefold())) + " "


def says(entry: Dict[str, Any]) -> List[str]:
    """Where to read what a thing is, best first: the person's own words, then the
    title its page showed when it was checked."""
    seen = re.search(r"titled “([^”]{1,120})”", str((entry.get("seen") or {}).get("said") or ""))
    cli = entry.get("cli") or {}
    line = _words(f"command line {cli.get('maker') or ''}") if cli.get("tested_at") and cli["apollo"] != "nothing" else _words("")     # `B2911`
    return [line, _words(entry.get("kind")), _words(entry.get("notes")), _words(entry.get("name")), _words(seen.group(1) if seen else "")]


def _sheets(owner: Optional[str]) -> List[Dict[str, Any]]:
    from services.memory.skills import SkillsManager
    from src.constants import DATA_DIR
    try:
        return [s for s in SkillsManager(DATA_DIR).load_active(owner=owner) if s.get("fits") and s.get("status") == "published"]
    except Exception:  # noqa: BLE001 — with no skills to read, a request is made as it always was
        logger.warning("the gear sheets could not be read", exc_info=True)
        return []


@lru_cache(maxsize=1)
def _shipped() -> Tuple[Tuple[str, Tuple[str, ...]], ...]:
    """`((sheet, the words it fits), …)` for the sheets that ship."""
    from services.memory.skill_format import Skill
    root = Path(__file__).resolve().parents[1] / "library" / "pantheon" / "skills"
    found = (Skill.from_markdown(p.read_text(encoding="utf-8")) for p in sorted(root.glob("*/SKILL.md")))
    return tuple((s.name, tuple(s.fits)) for s in found if s.fits)


def gear(entry: Dict[str, Any]) -> List[str]:
    """The names of the shipped sheets this thing fits, best first: what decides how it
    signs in and what only looks."""
    return [name for _, name in _gear_placed(entry)]


def _gear_placed(entry: Dict[str, Any]) -> List[Tuple[int, str]]:
    entry = {**entry, "cli": None}      # its web API's, whatever its command line is
    return [(n, s["name"]) for n, s in _placed(entry, [{"name": n, "fits": f} for n, f in _shipped()])]


def _placed(entry: Dict[str, Any], sheets: List[Dict[str, Any]]) -> List[Tuple[int, Dict[str, Any]]]:
    """`(which of the places said so, the sheet)`, the one its words name first at the front."""
    found: List[Tuple[int, int, str, Dict[str, Any]]] = []
    places = says(entry)
    for sheet in sheets:
        at = [(n, text.index(_words(word))) for n, text in enumerate(places) for word in sheet["fits"] if _words(word).strip() and _words(word) in text]
        if at:
            n, where = min(at)
            found.append((n, where, sheet["name"], sheet))
    return [(n, s) for n, _, _, s in sorted(found, key=lambda f: f[:3])]


def sheets_for(entry: Dict[str, Any], owner: Optional[str], sheets: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """The sheets that fit this thing, the one its words name first at the front."""
    out = [s for _, s in _placed(entry, _sheets(owner) if sheets is None else sheets)]
    # One with a command line and no web address is spoken to in one way.
    return out[:1] if says(entry)[0].strip() and not entry.get("url") else out


def of(entries: List[Dict[str, Any]], owner: Optional[str], most: int = SHEETS_MOST) -> List[Dict[str, Any]]:
    """The sheets for these things together, one for each at first, `most` in all."""
    all_ = _sheets(owner)
    each = [sheets_for(e, owner, all_) for e in entries]
    out: List[Dict[str, Any]] = []
    for depth in range(most):
        for sheets in each:
            if len(sheets) > depth and sheets[depth] not in out and len(out) < most:
                out.append(sheets[depth])
    return out


def words_of(sheets: List[Dict[str, Any]]) -> str:
    """The sheets as the model reads them."""
    from services.memory.skill_injection import _render_one_body
    return "\n".join(_render_one_body(s) + ("\nProof: " + "; ".join(str(v) for v in s["verification"]) if s.get("verification") else "") for s in sheets)


# ── how it signs in ──────────────────────────────────────────────────────────

Headers = Dict[str, str]
FORM = "application/x-www-form-urlencoded"


class SignIn(NamedTuple):
    """How one maker takes a login. `key` and `login` are the headers a request
    carries with a key, and with a name and a password; `None` is what everything
    without an entry here does (Bearer, and HTTP Basic), and a function picks by what
    the login looks like. A maker that wants a session instead has `first`, the request
    that opens one: `keep` is where its token stands in the answer (`""` is all of it,
    `header:` a header of it), `then` the headers that carry it, `writes` one more that
    a change needs, `last` the request that ends it."""
    key: Optional[Union[Headers, Callable[[Dict[str, Any]], Headers]]] = None
    login: Optional[Headers] = None
    first: Optional[Union[Dict[str, Any], Callable[[Dict[str, Any]], Dict[str, Any]]]] = None
    keep: Dict[str, str] = {}
    then: Headers = {}
    writes: Headers = {}
    last: Optional[Dict[str, Any]] = None
    pam: bool = False           # a name with no realm is one of the machine's own accounts
    open_door: str = ""         # where the answer says it wants no login at all


def _netbox(login: Dict[str, Any]) -> Headers:
    return {"Authorization": "Bearer {secret}" if str(login.get("secret") or "").startswith("nbt_") else "Token {secret}"}


def _ticket(then: str) -> Dict[str, Any]:
    return {"first": {"request": "POST /api2/json/access/ticket", "form": True, "body": {"username": "{user}", "password": "{secret}"}},
            "keep": {"session": "data.ticket", "proof": "data.CSRFPreventionToken"}, "then": {"Cookie": then + "={session}"},
            "writes": {"CSRFPreventionToken": "{proof}"}, "pam": True}


def _json(request: str, **body: Any) -> Dict[str, Any]:
    return {"request": request, "body": body}


def _form(request: str, **body: Any) -> Dict[str, Any]:
    return {"request": request, "form": True, "body": body}


def _zabbix(method: str, params: Any) -> Callable[[Dict[str, Any]], Dict[str, Any]]:
    return lambda req: _json("POST " + req["path"].split("?")[0], jsonrpc="2.0", method=method, params=params, id=1)


def _omada(req: Dict[str, Any]) -> Dict[str, Any]:
    at = re.match(r"/openapi/v\d+/([0-9a-f]{16,64})/", req["path"])
    if not at:
        from src.infra_request import RequestRefused
        raise RequestRefused("Omada wants its own id in the path, like /openapi/v1/OMADA_ID/sites. The person reads it in Settings, Platform Integration, Open API.")
    return _json("POST /openapi/authorize/token?grant_type=client_credentials", omadacId=at.group(1), client_id="{user}", client_secret="{secret}")


_CEPH = {"Accept": "application/vnd.ceph.api.v1.0+json"}
_VEEAM = {"x-api-version": "1.2-rev1"}

#: By the name of the sheet. Each was read in its maker's own documents; the sheet
#: says which, and when. What is not here signs in as everything else does.
SIGN_INS: Dict[str, SignIn] = {
    "proxmox-ve": SignIn(key={"Authorization": "PVEAPIToken={user}={secret}"}, **_ticket("PVEAuthCookie")),
    "proxmox-backup": SignIn(key={"Authorization": "PBSAPIToken={user}:{secret}"}, **_ticket("PBSAuthCookie")),
    "opnsense": SignIn(key={"Authorization": "Basic {basic}"}),
    "pfsense": SignIn(key={"X-API-Key": "{secret}"}),
    "palo-alto": SignIn(key={"X-PAN-KEY": "{secret}"}),
    "unifi": SignIn(key={"X-API-KEY": "{secret}"}),
    "portainer": SignIn(key={"X-API-Key": "{secret}"}, first=_json("POST /api/auth", Username="{user}", Password="{secret}"),
                        keep={"session": "jwt"}, then={"Authorization": "Bearer {session}"}),
    "powerdns": SignIn(key={"X-API-Key": "{secret}"}, login={"X-API-Key": "{secret}"}),
    "netbox": SignIn(key=_netbox),
    "xcp-ng": SignIn(key={"Cookie": "authenticationToken={secret}"}),
    "vmware-vcenter": SignIn(first={"request": "POST /api/session"}, keep={"session": ""}, then={"vmware-api-session-id": "{session}"},
                             last={"request": "DELETE /api/session"}),
    "aruba-cx": SignIn(first={**_form("POST /rest/v10.13/login", username="{user}", password="{secret}"), "headers": {"x-use-csrf-token": "true"}},
                       keep={"session": "header:X-Csrf-Token"}, then={"X-Csrf-Token": "{session}"}, last={"request": "POST /rest/v10.13/logout"}),
    "synology": SignIn(first=_form("POST /webapi/entry.cgi", api="SYNO.API.Auth", version="6", method="login", account="{user}", passwd="{secret}", format="sid"),
                       keep={"session": "data.sid"}, then={"Cookie": "id={session}"},
                       last={"request": "GET /webapi/entry.cgi?api=SYNO.API.Auth&version=6&method=logout"}),
    "ceph": SignIn(first={**_json("POST /api/auth", username="{user}", password="{secret}"), "headers": _CEPH}, keep={"session": "token"},
                   then={"Authorization": "Bearer {session}"}, last={"request": "POST /api/auth/logout"}),
    "veeam": SignIn(first={**_form("POST /api/oauth2/token", grant_type="password", username="{user}", password="{secret}"), "headers": _VEEAM},
                    keep={"session": "access_token"}, then={"Authorization": "Bearer {session}"}, last={"request": "POST /api/oauth2/logout"}),
    "technitium-dns": SignIn(first=_form("POST /api/user/login", user="{user}", **{"pass": "{secret}"}), keep={"session": "token"},
                             then={"Authorization": "Bearer {session}"}, last={"request": "POST /api/user/logout"}),
    "pihole": SignIn(key=None, first=_json("POST /api/auth", password="{secret}"), keep={"session": "session.sid"}, then={"X-FTL-SID": "{session}"},
                     last={"request": "DELETE /api/auth"}, open_door="session.valid"),
    "nginx-proxy-manager": SignIn(first=_json("POST /api/tokens", identity="{user}", secret="{secret}"), keep={"session": "token"},
                                  then={"Authorization": "Bearer {session}"}),
    "omada": SignIn(first=_omada, keep={"session": "result.accessToken"}, then={"Authorization": "AccessToken={session}"}),
    "zabbix": SignIn(first=_zabbix("user.login", {"username": "{user}", "password": "{secret}"}), keep={"session": "result"},
                     then={"Authorization": "Bearer {session}"}),
}

#: What a maker wants on every request, and on one that sends something.
ALWAYS: Dict[str, Headers] = {"cisco-ios-xe": {"Accept": "application/yang-data+json"}, "ceph": _CEPH, "veeam": _VEEAM,
                              "juniper-junos": {"Accept": "application/json"}}
SENDING: Dict[str, Headers] = {"cisco-ios-xe": {"Content-Type": "application/yang-data+json"}, "juniper-junos": {"Content-Type": "application/xml"}}


def sign_in(entry: Dict[str, Any]) -> Optional[Tuple[str, SignIn]]:
    """`(the sheet's name, how it signs in)` for a thing whose maker has a way of its own."""
    return next(((name, SIGN_INS[name]) for name in gear(entry) if name in SIGN_INS), None)


def dressed(entry: Dict[str, Any], req: Dict[str, Any]) -> Dict[str, Any]:
    """The request with the headers its maker wants on every one, where it names none
    of its own."""
    from src.infra_request import READS
    have = {k.lower() for k in (req.get("headers") or {})}
    more: Headers = {}
    for name in gear(entry)[:1]:
        more.update(ALWAYS.get(name, {}))
        if req["method"] not in READS and req.get("body") is not None:
            more.update(SENDING.get(name, {}))
        if name == "kubernetes" and req["method"] == "PATCH":
            more["Content-Type"] = "application/merge-patch+json"
    more = {k: v for k, v in more.items() if k.lower() not in have}
    return {**req, "headers": {**more, **(req.get("headers") or {})}} if more else req


# ── what only looks ──────────────────────────────────────────────────────────

#: Words that do something, where a path or a query says what is wanted. Most makers
#: keep to a GET that only reads; enough do not that the words are held here for the
#: ones nobody here has read.
_DOES = frozenset("""add apply ban block clear commit create delete destroy disable disconnect downgrade edit enable erase exec execute factoryreset flush forget
 halt import install kick kill modify move off on poweroff poweron powercycle purge reboot remove rename replace reset restart restore resume revert rollback save set shutdown
 start stop suspend toggle trigger unblock uninstall unset update upgrade upload wipe write""".split())
#: Of those, the ones that say so wherever they stand: a query's own name, the end of
#: a longer word, or the word an id or a name comes after.
_PLAINLY = frozenset("""activate apply clear deactivate delete destroy disable enable erase exec execute factoryreset flush halt kill powercycle poweroff poweron
 purge reboot remove reset restart restore rollback shutdown toggle uninstall wipe""".split())
_SAYS_WHAT = re.compile(r"^(action|act|cmd|cmnd|command|do|exec|func|function|method|mode|op|operation|outlet|power|relay|switch|task|turn|type)$", re.I)
_A_COMMAND = re.compile(r"^(cmd|cmnd|command|exec)$", re.I)
_LOOKING = frozenset("describe display find get info list print query read search show stat state status version".split())
#: After a word that does something, these ask how that stands.
_HOW_IT_STANDS = frozenset("available check config count history info jobs last list log logs pending preview progress reason required results schedule settings state stats status tasks".split())
_ENDING = frozenset("action asp aspx cgi do htm html json jsp lua php xml".split())


def _parts(segment: str) -> List[str]:
    """`system_reboot.cgi` and `factory-reset`, in words."""
    out = re.findall(r"[a-z0-9]+", segment.lower())
    return out[:-1] if len(out) > 1 and "." in segment and out[-1] in _ENDING else out


def _acts(segment: str) -> bool:
    """Whether the last word of a path does something: it is such a word or begins
    with one, or ends in one (`system_reboot.cgi`, `Switch.Set`, and not
    `safe_to_destroy`), or runs one into the next (`rebootNow`, and not `restorePoints`)."""
    words = _parts(segment)
    if not words:
        return False
    first = re.match(r"[a-z]+(?=[A-Z])", segment)
    return words[0] in _DOES or "".join(words) in _DOES or words[-1] in _PLAINLY and "to" not in words or "." in segment and words[-1] in _DOES \
        or bool(first) and first[0] in _PLAINLY - {"restore"}


def _does(key: str, value: str) -> bool:
    """Whether one name and value of a query ask for something to be done."""
    said = re.findall(r"[a-z]+", value.lower())
    if _SAYS_WHAT.match(key) and set(said) & _DOES:
        return True
    if _A_COMMAND.match(key) and len(value.split()) > 1 and not set(said[:1]) & _LOOKING:
        return True                 # a command with something after it, and none that looks
    # flag-spelling: what a device takes for "no", whichever; anything else is a yes, and asks
    return "".join(_parts(key)) in _PLAINLY and value.strip().lower() not in ("0", "false", "no")


def _only_reads(req: Dict[str, Any]) -> bool:
    """A GET whose path and query ask for nothing to be done. The last word of the
    path, or one before an id, and what a query says is wanted: `/api/updates` and
    `?start=0` read, `/api/zones/delete`, `/reboot.cgi` and `?action=reboot` do not."""
    url = urlsplit(req["path"])
    path = [s for s in unquote(url.path).split("/") if s]
    if path and _acts(path[-1]) or len(path) > 1 and "".join(_parts(path[-2])) in _PLAINLY and not set(_parts(path[-1])) & _HOW_IT_STANDS:
        return False
    # Some services end a name at a “;” too.
    return not any(_does(k.strip(), v) for k, v in parse_qsl(url.query.replace(";", "&"), keep_blank_values=True))


def _straight(path: str) -> bool:
    """Whether a path is read the same by whoever reads it: nothing in it steps back
    out of what it begins with, and nothing after a “#” that one drops and another sends on."""
    return "#" not in path and not any(s.split(";")[0] in (".", "..") for s in re.split(r"[/\\]", unquote(unquote(urlsplit(path).path))))


def _shows(lines: Any) -> bool:
    """Commands of a switch that only show: each begins with the whole word, and holds
    nothing that could carry a second one or a place to write to."""
    return isinstance(lines, list) and bool(lines) and all(
        isinstance(c, str) and re.fullmatch(r"show [\w ./:,-]+", c.strip()) and not re.search(r"\b(redir\w*|tee|append)\b|tech-support \S", c) for c in lines)


def _once(pairs: Any) -> Dict[str, Any]:
    """Names and values, each name once: which of two a maker reads is its own affair,
    so a request that says one thing twice is not one held here."""
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("a name twice")
    return out


_PLAIN_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,60}\Z")


def _fields(pairs: List[Tuple[str, str]]) -> Optional[Dict[str, str]]:
    """The fields of a query or a form, or None where a service could read a name as
    another one here: one with a space, a bracket or a letter's other case in it."""
    if not all(_PLAIN_NAME.match(k) for k, _ in pairs) or len({k.casefold() for k, _ in pairs}) != len(pairs):
        return None
    return dict(pairs)


def _body(req: Dict[str, Any]) -> Any:
    body = req.get("body")
    if isinstance(body, str):
        try:
            return json.loads(body, object_pairs_hook=_once)
        except (ValueError, RecursionError):
            return None
    return body


def _asked(req: Dict[str, Any]) -> Optional[Dict[str, str]]:
    """What a request asks for in its query or, sent as a form, in its fields: one place
    or the other, and None where that can't be said."""
    pairs = parse_qsl(urlsplit(req["path"]).query, keep_blank_values=True)
    if req["method"] == "POST":
        if pairs or not req.get("form") or not isinstance(req.get("body"), dict):
            return None
        return _fields([(str(k), str(v)) for k, v in req["body"].items()])
    return _fields(pairs)


def _eos(req) -> bool:
    if req["method"] != "POST":
        return _only_reads(req)
    b = _body(req)
    cmds = b["params"].get("cmds") if isinstance(b, dict) and isinstance(b.get("params"), dict) else None
    return req["path"] == "/command-api" and isinstance(cmds, list) and b.get("method") == "runCmds" and _shows([c for c in cmds if c != "enable"])


def _nxos(req) -> bool:
    if req["method"] != "POST":
        return _only_reads(req)
    b = _body(req)
    ask = b.get("ins_api") if isinstance(b, dict) and set(b) == {"ins_api"} else None
    return req["path"] == "/ins" and isinstance(ask, dict) and ask.get("type") in ("cli_show", "cli_show_ascii") \
        and _shows([c.strip() for c in str(ask.get("input") or "").split(";")])


def _junos(req) -> bool:
    if req["method"] != "POST":
        return bool(re.match(r"/rpc/get-[a-z0-9-]+(@|\?|/|$)", req["path"]))
    tags = re.findall(r"<([^\s/>!?]+)", str(req.get("body") or ""))
    return bool(re.fullmatch(r"/rpc/?(\?.*)?", req["path"])) and bool(tags) and "<!" not in str(req["body"]) \
        and re.fullmatch(r"\s*(<get-[\w-]+\s*/>\s*|<get-([\w-]+)>(?:(?!</?get-)[\s\S])*</get-\2>\s*)+", str(req["body"])) is not None


def _panos(req) -> bool:
    path = unquote(urlsplit(req["path"]).path)
    if path.startswith("/restapi/"):
        return req["method"] != "POST"
    if path.rstrip("/") not in ("/api", "/esp/restapi.esp"):
        return req["method"] != "POST" and _only_reads(req)
    ask = _asked(req)
    if ask is None:
        return False
    kind, act = ask.get("type"), ask.get("action")
    return (kind == "op" and re.fullmatch(r"\s*<show>(?:(?!</?show>)[\s\S])*</show>\s*", ask.get("cmd", "")) is not None and "<request" not in ask["cmd"]) or (kind == "log" and act in (None, "get")) \
        or (kind == "report" and act in (None, "get")) or (kind == "config" and act in ("get", "show"))


def _vyos(req) -> bool:
    if req["method"] != "POST":
        return _only_reads(req)
    b = _body(req)
    return isinstance(b, dict) and (req["path"] == "/retrieve" and b.get("op") in ("showConfig", "returnValues", "returnValue", "exists")
                                    or req["path"] == "/show" and b.get("op") == "show" and isinstance(b.get("path"), list)
                                    and all(isinstance(w, str) and re.fullmatch(r"[\w./:@-]+", w) for w in b["path"]))


def _mikrotik(req) -> bool:
    if req["method"] != "POST":
        return req["path"].startswith("/rest/") or _only_reads(req)      # there a GET is its `print`
    b = _body(req)
    if req["path"] == "/rest/ping":
        return isinstance(b, dict) and set(b) <= {"address", "count", "interface", "size"} and str(b.get("count") or "").isdecimal() and int(b["count"]) <= 10
    return bool(re.fullmatch(r"/rest(/[a-z0-9-]+)+/print", req["path"])) and (b is None or isinstance(b, dict) and set(b) <= {".proplist", ".query", "count-only"})


def _synology(req) -> bool:
    ask = _asked(req)
    return ask is not None and ask.get("method", "query" if ask.get("api") == "SYNO.API.Info" else "") in ("query", "list", "list_share", "get", "info", "getinfo", "status")


def _technitium(req) -> bool:
    if req["method"] == "POST" and not (req.get("form") and isinstance(req.get("body"), dict)):
        return False
    said = parse_qsl(urlsplit(req["path"]).query, keep_blank_values=True) + [(str(k), str(v)) for k, v in (req["body"].items() if req["method"] == "POST" else ())]
    if any(k.strip().casefold() == "import" and v.strip().casefold() != "false" for k, v in said):
        return False                # a lookup that writes what it found into a zone
    return bool(re.search(r"/(list|get|getTop|query|resolve|export|download|viewDS|status)$|/metrics/[\w-]+$", urlsplit(req["path"]).path))


_KEA = re.compile(r"(status|version|config|config-hash|build-report|statistic|statistic-get|subnet[46]|network[46]|lease[46]|reservation|stat-lease[46]|class|remote-\w+|ha-heartbeat|"
                  r"list-commands)(-get)?(-all|-page|-by-[a-z-]+|-list)?$")


def _kea(req) -> bool:
    b = _body(req)
    if req["method"] != "POST":
        return _only_reads(req)
    name = str(b.get("command") or "") if isinstance(b, dict) else ""
    return req["path"] == "/" and (name in ("list-commands", "config-test", "build-report", "stat-lease4-get", "stat-lease6-get", "subnet4-list", "subnet6-list", "network4-list",
                                            "network6-list") or "-get" in name and bool(_KEA.match(name)))


def _zabbix_looks(req) -> bool:
    b = _body(req)
    asks = b if isinstance(b, list) else [b]
    return _only_reads(req) if req["method"] != "POST" else urlsplit(req["path"]).path.endswith("/api_jsonrpc.php") and bool(asks) and all(
        isinstance(a, dict) and re.fullmatch(r"[a-z]+\.get", str(a.get("method") or "")) for a in asks)


def _posts(*paths: str) -> Callable[[Dict[str, Any]], bool]:
    """These fixed paths look though they are a POST; a GET as everywhere."""
    return lambda req: req["path"] in paths if req["method"] == "POST" else _only_reads(req)


def _gets(path: str) -> Callable[[Dict[str, Any]], bool]:
    """A GET as everywhere, and one path that reads though its last word does not say so."""
    return lambda req: req["method"] != "POST" and (bool(re.fullmatch(path, req["path"])) or _only_reads(req))


#: By the name of the sheet: whether a GET or a POST only looks. Read in the maker's
#: documents, like the sign-ins.
LOOKS: Dict[str, Callable[[Dict[str, Any]], bool]] = {
    "arista-eos": _eos, "cisco-nx-os": _nxos, "juniper-junos": _junos, "palo-alto": _panos, "vyos": _vyos, "mikrotik": _mikrotik, "synology": _synology,
    "technitium-dns": _technitium, "kea-dhcp": _kea, "zabbix": _zabbix_looks,
    "opnsense": lambda req: bool(re.fullmatch(r"/api/diagnostics/log/\w+/\w+|/api/core/service/search|/api/firewall/filter/search_?[rR]ule"
                                              r"|/api/diagnostics/firewall/query_?[sS]tates|/api/firewall/alias_util/find_?[rR]eferences|/api/[\w/]+/search_?\w*", req["path"]))
    if req["method"] == "POST" else _only_reads(req),
    "adguard-home": _posts("/control/clients/search", "/control/test_upstream_dns", "/control/version.json"),
    "netbox": _posts("/graphql/"),
    "pfsense": _gets(r"/api/v2/[\w/]+/apply"),                          # whether changes wait to be applied
    "proxmox-ve": _gets(r"/api2/json/nodes/[\w.-]+/apt/update"),        # the updates that wait
    "reverse-proxies": _posts("/adapt", "/v3/services/haproxy/configuration/raw?only_validate=true"),
}


def only_looks(entry: Dict[str, Any], req: Dict[str, Any]) -> bool:
    """Whether this request only asks. A GET, unless its maker is one that acts on
    those or its words say it does something; a POST only in a shape held above.
    Where the same words name two makers ("Palo Alto, kept in NetBox"), a GET is one
    that only asks on both."""
    from src.infra_request import READS
    if req["method"] not in (*READS, "POST") or req.get("save") or not _straight(req["path"]):
        return False
    held = [(n, LOOKS[name]) for n, name in _gear_placed(entry) if name in LOOKS]
    rules = [rule for n, rule in held if n == held[0][0]]
    if req["method"] == "POST":
        return any(rule(req) for rule in rules)
    return all(rule(req) for rule in rules) if rules else _only_reads(req)


#: Gear nothing here changes: a server's own controller can cut its power, its boot
#: and every other way in. The owner, 2026-12-25: *"zero destructive commands unless
#: backed up by tested blast radius, and other failsafes"*.
LOOKED_AT_ONLY = {"redfish": ("“{name}” is a server's management controller. Pantheon looks at it here and changes nothing on it: power, boot, firmware and accounts "
                              "there are the person's own to change, on its page.")}


def never_changed(entry: Dict[str, Any], req: Optional[Dict[str, Any]]) -> Optional[str]:
    """Why a request to this thing is never part of a change, or None."""
    from src.infra_request import READS
    if not req or req["method"] in READS:
        return None
    return next((LOOKED_AT_ONLY[name].format(name=entry["name"]) for name in gear(entry) if name in LOOKED_AT_ONLY), None)


#: Where a change is only written down until a second request makes it live, by the name
#: of the sheet: the path of a change, and the path that does. In the maker's documents.
_LIVE_BY = {"opnsense": ((re.compile(r"/api/firewall/(?:filter|source_nat|d_nat|one_to_one|npt)/(?:add|set|del|toggle|move)_?\w*(?:/|$)", re.I), "/api/firewall/filter/apply"),
                         (re.compile(r"/api/firewall/alias/(?:add|set|del|toggle|import)_?\w*(?:/|$)", re.I), "/api/firewall/alias/reconfigure"),
                         (re.compile(r"/api/unbound/settings/(?:add|set|del|toggle)_?\w*(?:/|$)", re.I), "/api/unbound/service/reconfigure"))}


def live_by(entry: Dict[str, Any], req: Optional[Dict[str, Any]]) -> Optional[str]:
    """The path that makes this change live on its gear, or None where it is at once."""
    if not req or req["method"] == "GET":
        return None
    return next((path for name in gear(entry) for changes, path in _LIVE_BY.get(name, ()) if changes.match(req["path"])), None)


def makes_live(entry: Dict[str, Any], req: Optional[Dict[str, Any]]) -> bool:
    return bool(req) and any(req["path"].split("?")[0].rstrip("/") == path for name in gear(entry) for _, path in _LIVE_BY.get(name, ()))


# ── whether it worked ────────────────────────────────────────────────────────

def _no_error(said: Any) -> bool:
    """Whether what stands under `error` says that there is none, as `null`, `[]` and `"0"` do."""
    return said in (None, "", False, [], {}) or isinstance(said, str) and said.strip().lower() in ("0", "none", "null", "no", "false", "ok", "success", "no error")


def failed_inside(body: str) -> Optional[str]:
    """Some makers answer HTTP 200 and say inside that it failed. What one says, for
    an answer to a change, or None. Only what they document as that: `success` or `ok`
    false, an `error` or `errors`, a `result` or `errorCode` that is not nought."""
    try:
        got = json.loads(body)
    except (ValueError, RecursionError):
        m = re.search(r"<response[^>]*status=\"error\"[\s\S]{0,600}", body[:4000])
        return " ".join(re.sub(r"<[^>]+>", " ", m.group(0)).split())[:300] or "it answered with an error" if m else None
    for one in got if isinstance(got, list) else [got]:
        if not isinstance(one, dict):
            continue
        code = one.get("errorCode", one.get("result") if "text" in one or isinstance(got, list) else None)
        if one.get("success") is False or one.get("ok") is False or not _no_error(one.get("error")) \
                or isinstance(one.get("errors"), (list, dict, str)) and not _no_error(one["errors"]) \
                or str(one.get("status")).lower() in ("error", "invalid-token", "fail", "failed", "failure") or one.get("result") == "failed" \
                or isinstance(code, int) and not isinstance(code, bool) and code != 0:
            return json.dumps({k: v for k, v in one.items() if k not in ("jsonrpc", "id")}, ensure_ascii=False)[:300]
    return None


__all__ = ["ALWAYS", "LOOKS", "SENDING", "SIGN_INS", "SignIn", "dressed", "failed_inside", "gear", "live_by", "makes_live", "never_changed", "of", "only_looks", "sheets_for", "sign_in", "words_of"]
