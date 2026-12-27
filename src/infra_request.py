# SPDX-License-Identifier: AGPL-3.0-or-later
"""One web request to a thing on a person's map, signed in with the login they
linked to it. `B2727`.

The owner, 2026-12-25: *"the vault is where the credentials get injected in for
Apollo to fully (and I mean fully) automate NetOps"*. Much of a network has no
shell to run a command in and a web API instead: this is the way to that half.

WHAT THE MODEL GIVES: the thing's name, a method, a path, and what to send. The
address is the map's, and the login is the one the person linked. Where a value
of it goes is written `{user}`, `{secret}` or `{otp}`, in a header or in what is
sent, never in the path; with none of those written, a login signs in as HTTP
Basic and a key as a Bearer token.

WHERE A SECRET IS. Read from the vault as the request is made, put in here, and
handed to the one process that sends it on its standard input. That process is
the system's own Python, isolated from the folder it starts in, so nothing a
model wrote there is loaded beside a login. Not in the call the model made, the
card, the command line, an environment, a log or what comes back: an answer has
every spelling of the login taken out of it (`secrets_of`), and with them whatever
the service itself answered under a name like token or password (`redact`).

WHERE IT IS SENT: to the address the map has, resolved and checked first by the
same `reach` a check uses (untrusted networks, loopback and link-local are
refused after a name resolves too), and then to exactly that address. Over
https the certificate must be one this machine trusts, or the very one the
person pinned on the login, compared before a byte of the request is sent. No
redirect is followed: a service that answers with one is reported, not obeyed.
A login is sent only to an address it names (`infra._login_for`'s `here`), and
never over plain http to a public address.
"""

from __future__ import annotations

import base64
import binascii
import html
import ipaddress
import json
import re
import shlex
import unicodedata
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, quote_plus, urlsplit

from src import device_secrets as D

METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE")
READS = ("GET", "HEAD")
PATH_MAX = 2000
BODY_MAX = 32_000
HEADERS_MAX = 12
SECONDS = 30
ANSWER_MAX = 200_000
SHOWN_MAX = 6000
SAVES_MAX = 6
#: What a saved value may be when it goes into a path: an id, never a way out
#: of the path it is put in.
PLAIN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@=+-]{0,199}\Z")
#: `{name}`, and not `${name}` or `{{name}}`, which belong to what is being sent.
_SLOT = re.compile(r"(?<![$\{])\{([a-z][a-z0-9_]{0,30})\}(?!\})")
LOGIN_SLOTS = ("user", "secret", "otp")
_HEADER = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,60}\Z")
#: Not a caller's: what frames the request, and what makes one method or path another.
_NOT_HEADERS = {"host", "content-length", "transfer-encoding", "connection", "proxy-authorization", "te", "upgrade",
                "x-http-method-override", "x-http-method", "x-method-override", "x-original-url", "x-rewrite-url"}
#: Where a service looks for a login. Any other header (a browser's name, the
#: page before) is one that gets written to logs.
_AUTH_HEADER = re.compile(r"auth|token|key|secret|passw|credential|session|cookie", re.I)


class RequestRefused(ValueError):
    """A sentence: why the request was not sent."""


# ── what is asked for ────────────────────────────────────────────────────────

#: Letters by their class that no one can see: blank ones (Hangul's fillers, an
#: empty Braille cell) and ones that only join what stands beside them.
_BLANK = frozenset("\u034f\u115f\u1160\u17b4\u17b5\u180b\u180c\u180d\u2800\u3164\uffa0")


def unseen(text: str) -> bool:
    """Whether `text` holds a letter a person can't see on a card, or one that
    turns the ones around it: what they said yes to would not be what they read."""
    return any((unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp") or c in _BLANK) and c not in "\n\t"
               or _SHAPES.match(c) and not unicodedata.category(was).startswith("S") for was, c in zip("a" + text, text))


#: What picks a letter's shape and is no letter itself. After a symbol it is part of it (⚠️);
#: anywhere else it can't be seen.
_SHAPES = re.compile("[\ufe00-\ufe0f\U000e0100-\U000e01ef]")


_NO_SPACES = re.compile("[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]")


def holds(text: str, expect: str) -> bool:
    """Whether an answer says what a check expects: “active” is not said by “inactive”,
    nor “healthy” by “unhealthy”."""
    want = " ".join(expect.casefold().split())
    # Only where words are written apart: in Chinese or Thai a letter before it is no part of it.
    begins = r"(?<![^\W\d_])" if want[:1].isalpha() and not _NO_SPACES.match(want) else ""
    return bool(want) and re.search(begins + re.escape(want), " ".join(text.casefold().split())) is not None


#: What stands where a login should, in the words of whoever has none to write.
_STAND_IN = re.compile(r"[{<\[][^{}<>\[\]]{1,40}[}>\]]|\byour[_ -]?\w*(?:key|token|secret|password)\b", re.I)


def meant(raw: Any, known: Any = ()) -> Tuple[Any, bool]:
    """`B2919`. A request as a small model writes it, read for what it means:
    `(the request, whether a login was left for Pantheon to put in)`.

    A document's example signs in with `X-API-Key: {api_key}`, and a model copies that,
    or asks the person for the key, though the linked login goes in by itself. A header
    that is for a login and holds only a stand-in for one is left out. And what is sent
    is often written after the path, as documents print it."""
    if isinstance(raw, str):
        raw = {"request": raw}
    if not isinstance(raw, dict):
        return raw, False
    line = str(raw.get("request") or "").strip()
    head = re.match(r"([A-Za-z]+ +/\S*)\s+([\[{].*)\Z", line, re.S)
    if head and all(raw.get(k) in (None, "") for k in ("body", "data", "json")):
        try:
            raw = {**raw, "request": head[1], "body": json.loads(head[2])}
        except ValueError:
            pass        # not what is sent: the refusal of the path says so
    left = False
    if isinstance(raw.get("headers"), dict):
        fills = {f"{{{n}}}" for n in (*LOGIN_SLOTS, *known)}
        kept = {k: v for k, v in raw["headers"].items()
                if not (_AUTH_HEADER.search(str(k)) and _STAND_IN.search(str(v)) and not any(f in str(v) for f in fills))}
        left = len(kept) < len(raw["headers"])
        raw = {**raw, "headers": kept}
    return raw, left


def from_curl(command: str, entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The request a `curl` line to `entry`'s own web address makes, or None."""
    try:
        words_ = shlex.split(command)
    except ValueError:
        return None
    if not words_ or words_[0] != "curl":
        return None
    out: Dict[str, Any] = {"headers": {}}
    method, at, it = "", "", iter(words_[1:])
    for w in it:
        if w in ("-X", "--request"):
            method = next(it, "")
        elif w in ("-H", "--header"):
            name, _, value = next(it, "").partition(":")
            out["headers"][name.strip()] = value.strip()
        elif w in ("-d", "--data", "--data-raw", "--data-binary", "--json"):
            out["body"] = next(it, "")
        elif w in ("-u", "--user", "-o", "--output", "-m", "--max-time", "-w", "--write-out"):
            next(it, "")
        elif w.startswith("-X") and len(w) > 2:
            method = w[2:]
        elif not w.startswith("-"):
            at = at or w
    url = urlsplit(at if "://" in at else "//" + at)
    if not entry.get("url") or url.hostname not in (entry.get("at"), entry.get("address"), urlsplit(entry["url"]).hostname):
        return None
    out["request"] = f"{(method or ('POST' if 'body' in out else 'GET')).upper()} {url.path or '/'}{'?' + url.query if url.query else ''}"
    if isinstance(out.get("body"), str):
        try:
            out["body"] = json.loads(out["body"])
        except ValueError:
            pass        # a form, or text: sent as it stands
    out, _ = meant(out)
    out["headers"] = {k: v for k, v in out["headers"].items() if k.lower() not in ("content-type", "accept")}
    return {k: v for k, v in out.items() if v}


def parse(raw: Any) -> Dict[str, Any]:
    """`{method, path, headers?, body?, form?, save?}` from what a model wrote:
    `"POST /api/x"`, or an object with a method and a path. Raises a sentence."""
    if isinstance(raw, str):
        raw = {"request": raw}
    if not isinstance(raw, dict):
        raise RequestRefused("A request is a method and a path, like “GET /api/status”.")
    line = str(raw.get("request") or "").strip()
    method, path = str(raw.get("method") or "").strip().upper(), str(raw.get("path") or "").strip()
    if line:
        first, _, rest = line.partition(" ")
        method, path = (first.upper(), rest.strip()) if rest else (method or "GET", first)
    method = method or "GET"
    if method not in METHODS:
        raise RequestRefused(f"“{method[:20]}” is not a method. It is one of {', '.join(METHODS)}.")
    if "://" in path.split("?", 1)[0]:
        raise RequestRefused("Give only the path, like /api/status. The address is the map's.")
    if not path.startswith("/") or path.startswith("//") or len(path) > PATH_MAX \
            or any(ord(c) <= 32 or ord(c) > 126 or c in "\"'<>\\^`" for c in path):
        raise RequestRefused("“path” starts with one “/” and has no spaces, like /api/v1/rules?limit=5.")
    if any(f"{{{slot}}}" in path for slot in LOGIN_SLOTS):
        raise RequestRefused("A login never goes in a path, where it would be written to logs. Put it in a header "
                             "or in what is sent.")
    out: Dict[str, Any] = {"method": method, "path": path}
    headers = raw.get("headers") or {}
    if not isinstance(headers, dict) or len(headers) > HEADERS_MAX:
        raise RequestRefused(f"“headers” is an object of at most {HEADERS_MAX} names and values.")
    clean = {}
    for name, value in headers.items():
        text = str(value)
        if not _HEADER.match(str(name)) or str(name).lower() in _NOT_HEADERS or len(text) > 2000 \
                or re.search(r"[\r\n\x00]", text):
            raise RequestRefused(f"“{str(name)[:40]}” is not a header that can be sent.")
        if not _AUTH_HEADER.search(str(name)) and any(s in _SLOT.findall(text) for s in ("secret", "otp")):
            raise RequestRefused(f"“{name}” is a header services write to their logs. A login goes in one made for it, "
                                 "like Authorization or X-API-Key, or in what is sent.")
        clean[str(name)] = text
    if clean:
        out["headers"] = clean
    body = raw.get("body", raw.get("data", raw.get("json")))
    if body not in (None, ""):
        if method in READS:
            raise RequestRefused(f"A {method} sends nothing. Put what it asks for in the path.")
        if len(body if isinstance(body, str) else json.dumps(body)) > BODY_MAX:
            raise RequestRefused(f"What is sent is at most {BODY_MAX} characters.")
        out["body"] = body
        if raw.get("form") is True:
            if not isinstance(body, dict):
                raise RequestRefused("With “form”, “body” is an object of fields.")
            out["form"] = True
    if unseen(json.dumps([clean, body], ensure_ascii=False)) or isinstance(body, str) and unseen(body.replace("\r", "")):
        raise RequestRefused("It holds letters that can't be seen on a card. Write it without them.")
    save = raw.get("save") or {}
    if not isinstance(save, dict) or len(save) > SAVES_MAX or not all(
            re.fullmatch(r"[a-z][a-z0-9_]{0,30}", str(k)) and str(k) not in LOGIN_SLOTS
            and isinstance(v, str) and 0 < len(v) <= 120 for k, v in save.items()):
        raise RequestRefused("“save” is {name: where it is in the answer}, like {\"rule\": \"data.id\"}.")
    if save:
        out["save"] = {str(k): v for k, v in save.items()}
    return out


def slots(req: Dict[str, Any]) -> List[str]:
    """Every `{name}` written in a request."""
    text = req["path"] + json.dumps([req.get("headers") or {}, req.get("body")])
    return list(dict.fromkeys(_SLOT.findall(text)))


def words(req: Dict[str, Any]) -> str:
    """One line for a card: the method, the path, and what is sent."""
    body = req.get("body")
    said = "" if body is None else " " + (body if isinstance(body, str) else json.dumps(body, ensure_ascii=False))
    heads = "".join(f"\n{k}: {v}" for k, v in (req.get("headers") or {}).items())
    return f"{req['method']} {req['path']}{said}{heads}"


def touches_network(req: Dict[str, Any]) -> bool:
    from src.infra_plan import NETWORK_WORDS
    return req["method"] not in READS and bool(NETWORK_WORDS.search(words(req)))


# ── putting the login in, and taking it out of what comes back ───────────────

def _fill(value: Any, have: Dict[str, str]) -> Any:
    if isinstance(value, str):
        return _SLOT.sub(lambda m: have.get(m.group(1), m.group(0)), value)
    if isinstance(value, dict):
        return {k: _fill(v, have) for k, v in value.items()}
    if isinstance(value, list):
        return [_fill(v, have) for v in value]
    return value


def _path_value(name: str, value: str) -> str:
    # A Proxmox task id holds a “!”, which is written as %21 and ends nothing.
    if not PLAIN.match(value.replace("!", "")):
        raise RequestRefused(f"What came back for “{name}” is not a plain id, so it was not put in a path.")
    return quote(value, safe="")


def signed(req: Dict[str, Any], login: Optional[Dict[str, Any]], saved: Dict[str, str],
           cookies: Optional[Dict[str, str]] = None) -> Tuple[Dict[str, str], Optional[bytes], str]:
    """`(headers, what is sent, the path)` with every slot filled. Raises for a
    slot nothing fills: a request with a hole in it is not the one approved."""
    have = dict(saved)
    if login:
        have.update({"user": login.get("username") or "", "secret": login.get("secret") or "",
                     "otp": login.get("otp") or ""})
    for name in slots(req):
        if name in LOGIN_SLOTS and not login:
            raise RequestRefused(f"It uses {{{name}}}, and no login is linked to it that may be used here.")
        if not have.get(name):
            raise RequestRefused(f"Nothing is known for {{{name}}}: " + (
                "the login has none." if name in LOGIN_SLOTS else "no step before it saved one."))
    path = _SLOT.sub(lambda m: _path_value(m.group(1), have[m.group(1)]), req["path"])
    headers = {k: _fill(v, have) for k, v in (req.get("headers") or {}).items()}
    low = {k.lower() for k in headers}
    body = None
    if req.get("body") is not None:
        filled = _fill(req["body"], have)
        if req.get("form"):
            body = "&".join(f"{quote(str(k), safe='')}={quote(str(v), safe='')}" for k, v in filled.items()).encode()
            kind = "application/x-www-form-urlencoded"
        elif isinstance(filled, str):
            as_json = req["body"].lstrip()[:1] in ("{", "[")
            # A value put into text can't end what it stands in: in JSON it is
            # written as JSON writes it, elsewhere it is a plain id or nothing.
            for name, value in have.items():
                if f"{{{name}}}" in req["body"] and name not in LOGIN_SLOTS and not as_json and not PLAIN.match(value):
                    raise RequestRefused(f"What came back for “{name}” is not a plain id, so it was not put in what is sent.")
            if as_json:
                filled = _fill(req["body"], {k: json.dumps(v)[1:-1] for k, v in have.items()})
            body, kind = filled.encode(), "application/json" if as_json else "text/plain"
        else:
            body, kind = json.dumps(filled).encode(), "application/json"
        if "content-type" not in low:
            headers["Content-Type"] = kind
    if cookies and "cookie" not in low:
        headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
    # A login nobody said where to put: how the two kinds are used everywhere.
    if login and login.get("secret") and not cookies and "authorization" not in low \
            and not any(s in slots(req) for s in LOGIN_SLOTS) and not _carries_saved(req, saved):
        if login.get("kind") == "key":
            headers["Authorization"] = f"Bearer {login['secret']}"
        else:
            pair = f"{login.get('username') or ''}:{login['secret']}".encode()
            headers["Authorization"] = "Basic " + base64.b64encode(pair).decode()
    for value in headers.values():
        if re.search(r"[\r\n\x00]", value) or not value.isascii():
            raise RequestRefused("A header would hold a line break or a letter headers can't carry, so it was not sent.")
    return headers, body, path


def _carries_saved(req: Dict[str, Any], saved: Dict[str, str]) -> bool:
    """A header that carries what an earlier step saved is how it signs in."""
    return any(name in saved for v in (req.get("headers") or {}).values() for name in _SLOT.findall(v))


def secrets_of(login: Optional[Dict[str, Any]], headers: Dict[str, str], extra: List[str]) -> List[str]:
    """Every spelling of what must never come back."""
    out = [v for v in extra if v]
    if login:
        secret, user = login.get("secret") or "", login.get("username") or ""
        out += [secret, login.get("otp") or ""]
        if secret:
            for raw in (f"{user}:{secret}".encode(), secret.encode()):
                for spelled in (base64.b64encode(raw).decode(), base64.urlsafe_b64encode(raw).decode()):
                    out += [spelled, spelled.rstrip("=")]
            for quoted in (quote(secret, safe=""), quote(secret), quote_plus(secret)):
                out += [quoted, re.sub(r"%[0-9A-F]{2}", lambda m: m.group(0).lower(), quoted)]
            out += [json.dumps(secret)[1:-1], json.dumps(secret, ensure_ascii=False)[1:-1], html.escape(secret),
                    html.escape(secret, quote=False), secret.encode().hex()]
    for name in ("Authorization", "Cookie"):
        if headers.get(name):
            out.append(headers[name].split(" ", 1)[-1])
    return [v for v in dict.fromkeys(out) if len(v) >= 3]


def _communities(value: Any) -> Any:
    """What stands under an SNMP community's name, without the name each goes by."""
    if isinstance(value, str):
        return "••••" if D.keeps("community", value) else value
    if isinstance(value, list):
        return [_communities({"name": v})["name"] if isinstance(v, str) else _communities(v) for v in value]
    if isinstance(value, dict):
        return {k: _communities(v) if k in ("name", "string", "data", "community") else v for k, v in value.items()}
    return value


def redact(value: Any, secrets: Any = (), under: bool = False) -> Any:
    """An answer without `secrets`, and without what a service gives out under a
    secret's name, however deep: there, a number in an object stays (an id)."""
    from src.vault import scrub
    if isinstance(value, dict):
        out = {}
        # `{"name": "DB_PASSWORD", "value": "…"}`: the secret's name stands beside it.
        told = next((str(value[k]) for k in ("name", "key", "Name", "Key") if isinstance(value.get(k), str)), "")
        if told and D.NAME.search(told):
            value = {k: "••••" if k in ("value", "Value") and v not in (None, "") else v for k, v in value.items()}
        for k, v in value.items():
            named = bool(D.NAME.search(str(k))) and " " not in str(k)
            hide = named and isinstance(v, (str, int)) and str(v)
            if D.COMMUNITY.search(str(k)):
                v = _communities(v)
            # A line of a configuration may be the name itself, with its lines under it.
            name = D.shown(scrub(str(k), secrets))
            out[name if name not in out else f"{name} ({len(out)})"] = "••••" if hide else redact(v, secrets, under or named)
        return out
    if isinstance(value, list):
        return ["••••" if under and isinstance(v, (str, int)) else redact(v, secrets, under) for v in value]
    if isinstance(value, str):
        if under:
            return "••••" if value else ""
        # `DB_PASSWORD=…`, as a container's own settings hold it, or a configuration's lines.
        return D.shown(scrub(html.unescape(scrub(value, secrets)), secrets))
    return value


#: What is a page's code, to its end or the page's, and any other tag.
_TAGS = re.compile(r"<(script|style)\b.*?(?:</\1>|\Z)|<[^<>]+>", re.S | re.I)


def shown(body: str, secrets: List[str], *, path: str = "", limit: int = SHOWN_MAX) -> str:
    """An answer as a model or a card may have it. `path` is what was asked: what is
    listed under a name there says that name nowhere in the answer."""
    from src.vault import scrub
    try:
        got = json.loads(body)
        if D.COMMUNITY.search(urlsplit(path).path.rstrip("/").rsplit("/", 1)[-1]):
            got = _communities(got)
        text = json.dumps(redact(got, secrets), ensure_ascii=False, separators=(",", ":"))
    except (ValueError, RecursionError):
        text = D.shown(scrub(re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", body), secrets))
        if text.lstrip()[:1] == "<":        # a page, not an answer: its words
            text = " ".join(_TAGS.sub(" ", text).split())
        text = html.unescape(text)
    text = scrub(text, secrets)
    return text if len(text) <= limit else text[:limit] + f"… ({len(text) - limit} more characters)"


def dig(body: str, path: str) -> str:
    """The value at `data.rules.0.id` in a JSON answer, or a sentence raised."""
    try:
        at = json.loads(body)
        for part in [] if path in ("", "$") else path.replace("[", ".").replace("]", "").lstrip("$.").split("."):
            at = at[int(part)] if isinstance(at, list) else at[part]
    except (ValueError, KeyError, IndexError, TypeError, RecursionError):
        raise RequestRefused(f"The answer has nothing at “{path}”.") from None
    if not isinstance(at, (str, int, float)) or isinstance(at, bool) or not str(at):
        raise RequestRefused(f"What the answer has at “{path}” is not one value.")
    return str(at)


def is_secret(name: str, path: str, value: str) -> bool:
    """Whether a value saved from an answer is one to keep out of sight."""
    return D.keeps(name, value) or D.keeps(path, value) or len(value) > 64


# ── sending it ───────────────────────────────────────────────────────────────

# Run where the person's checks run, with the standard library alone. What to
# send comes on standard input, so no value of a login is on a command line or in
# an environment another process could read. The certificate is compared before
# anything is written, and all of it ends by one deadline, however slowly the
# other end drips.
_SEND = r'''
import base64, hashlib, http.client, json, os, socket, ssl, sys, time
q = json.load(sys.stdin)
ends = time.monotonic() + q["seconds"]
out = {}
class C(http.client.HTTPConnection):
    def connect(self):
        s = socket.create_connection((q["address"], q["port"]), timeout=q["seconds"])
        if q["tls"]:
            if q.get("pin"):
                ctx = ssl.create_default_context()
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
            else:
                ctx = ssl.create_default_context(cafile=os.environ.get("SSL_CERT_FILE") or None)
            s = ctx.wrap_socket(s, server_hostname=q["host"])
            der = s.getpeercert(binary_form=True) or b""
            if q.get("pin") and hashlib.sha256(der).hexdigest().upper() != q["pin"]:
                s.close()
                raise ssl.SSLError("it is not the certificate that was pinned")
            out["tls"] = s.version()
        self.sock = s
try:
    c = C(q["host"], q["port"], timeout=q["seconds"])
    body = base64.b64decode(q["body"]) if q.get("body") is not None else None
    c.connect()
    out["sent"] = True
    c.request(q["method"], q["path"], body=body, headers=q["headers"])
    r = c.getresponse()
    data = b""
    while len(data) < q["max"]:
        left = ends - time.monotonic()
        if left <= 0:
            raise TimeoutError("it was still answering")
        if c.sock:
            c.sock.settimeout(left)
        some = r.read1(min(65536, q["max"] - len(data)))
        if not some:
            break
        data += some
    out.update(status=r.status, headers=[[k, v] for k, v in r.getheaders()], body=base64.b64encode(data).decode())
except ssl.SSLError as e:
    out["tls_error"] = str(e)[:200]
except OSError as e:
    out["error"] = (type(e).__name__ + ": " + str(e))[:200]
except http.client.HTTPException as e:
    out["error"] = type(e).__name__
print(json.dumps(out))
'''
#: The system's own Python, by its path and isolated (`-I`): not one on a search
#: path, and nothing from the folder it starts in.
_PYTHONS = ("/usr/bin/python3", "/usr/local/bin/python3")


def _public(address: str) -> bool:
    try:
        return ipaddress.ip_address(address).is_global
    except ValueError:
        return True


def explicit(req: Dict[str, Any], saved: Dict[str, str]) -> bool:
    """Whether a request says for itself how it signs in."""
    low = {k.lower() for k in (req.get("headers") or {})}
    return "authorization" in low or "cookie" in low or any(s in slots(req) for s in LOGIN_SLOTS) or _carries_saved(req, saved)


def lean(value: Any, row: bool = False) -> Any:
    """An answer whose rows are without their empty fields, which say nothing and cost
    as much to read as the ones that do. What is empty outside a row stays: that there
    are no rules is an answer."""
    if isinstance(value, dict):
        out = {k: lean(v, row) for k, v in value.items()}
        return {k: v for k, v in out.items() if v not in (None, "", [], {})} if row else out
    if isinstance(value, list):
        return [lean(v, True) for v in value]
    return value


def holding(value: Any, word: str) -> Any:
    """The rows of an answer's lists that hold `word`, and what stands around them;
    None where nothing does."""
    if isinstance(value, dict):
        kept = {k: holding(v, word) for k, v in value.items() if isinstance(v, (dict, list))}
        kept = {k: v for k, v in kept.items() if v is not None}
        if kept or not any(word in str(v).casefold() for v in value.values()):
            return kept or None
        return value
    if isinstance(value, list):
        rows = [v for v in value if word in json.dumps(v, ensure_ascii=False).casefold()]
        return rows or None
    return None


def answered(body: str, secrets: List[str], *, find: str = "", path: str = "", limit: int = SHOWN_MAX) -> str:
    """What a look brings back: without empty fields, and only the rows that hold
    `find` where one was asked for."""
    try:
        got = lean(json.loads(body))
    except (ValueError, RecursionError):
        if find:
            lines = [line for line in body.splitlines() if find.casefold() in line.casefold()]
            if lines and body.lstrip()[:1] != "<":
                return shown("\n".join(lines), secrets, limit=limit)
        return shown(body, secrets, path=path, limit=limit)
    if find:
        rows = holding(got, find.casefold())
        if rows is None:
            return f"Nothing in the answer holds “{find}”. The whole answer: " + shown(json.dumps(got), secrets, path=path, limit=limit // 2)
        got = rows
    return shown(json.dumps(got), secrets, path=path, limit=limit)


async def send(place: Any, entry: Dict[str, Any], req: Dict[str, Any], *, login: Optional[Dict[str, Any]] = None,
               pin: str = "", saved: Optional[Dict[str, str]] = None, hidden: Optional[List[str]] = None,
               cookies: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Send one request from `place` (`infra_check.From`, open). `{status, ok,
    body, text, location, hidden}`; `body` is for this module's callers only and
    `text` is what may be shown. Raises `RequestRefused` when it was not sent."""
    import shlex
    url = entry.get("url") or ""
    if not url:
        raise RequestRefused(f"“{entry['name']}” has no web address on the map: it needs an address and a port.")
    parts = urlsplit(url)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    headers, body, path = signed(req, login, saved or {}, cookies)
    carries = login is not None or cookies or any(n in (saved or {}) for n in slots(req))
    reached = await place.reach(parts.hostname, port)
    if reached.get("refused"):
        raise RequestRefused(str(reached["refused"]))
    if reached.get("result") != "connected":
        raise RequestRefused(f"“{entry['name']}” did not answer at {parts.hostname}:{port}.")
    address = str(reached.get("address") or place.mapped.get(parts.hostname) or parts.hostname)
    if carries and parts.scheme == "http" and _public(address):
        raise RequestRefused(f"“{entry['name']}” is at a public address over plain http, so its login was not sent. "
                             "Give it https on the map.")
    secrets = secrets_of(login, headers, list(hidden or []) + list((cookies or {}).values()))
    ask = {"address": address, "host": parts.hostname, "port": port, "tls": parts.scheme == "https",
           "pin": pin.replace(":", "").upper(), "method": req["method"], "path": path, "seconds": SECONDS,
           "headers": {"User-Agent": "Pantheon", "Accept": "application/json, */*", **headers}, "max": ANSWER_MAX,
           "body": base64.b64encode(body).decode() if body is not None else None}
    script = shlex.quote(_SEND)
    command = "".join(f"if [ -x {p} ]; then exec {p} -I -c {script}; fi; " for p in _PYTHONS) + "exit 127"
    r = await place.place.run(command, place.place.base(), {}, SECONDS + 10.0, stdin=json.dumps(ask))
    try:
        got = json.loads((r.get("stdout") or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        if r.get("exit_code") == 127:
            raise RequestRefused(f"The request to “{entry['name']}” could not be made from {place.words}: there is no "
                                 "Python there to send it.") from None
        got = {"error": "TimeoutError" if r.get("timed_out") else "Interrupted", "sent": True}
    if got.get("tls_error"):
        why = "not the one you trusted for it" if pin else "not signed by an authority this machine knows"
        raise RequestRefused(f"“{entry['name']}” showed a certificate that is {why}, so nothing was sent. The person "
                             "can look at it and trust it on the Network page, in its details.")
    if got.get("error"):
        if not got.get("sent"):
            raise RequestRefused(f"“{entry['name']}” stopped answering before anything was sent.")
        # It broke after it left: what it did there is not known.
        return {"status": got.get("status"), "ok": False, "body": "",
                "text": f"no whole answer came back ({got['error'].split(':')[0]})",
                "location": "", "cookies": {}, "hidden": secrets, "heads": {}, "unknown": req["method"] not in READS}
    try:
        text = base64.b64decode(got.get("body") or "").decode("utf-8", "replace")
    except (binascii.Error, ValueError):
        text = ""
    jar = {}
    location = ""
    for name, value in got.get("headers") or []:
        if name.lower() == "set-cookie":
            pair = value.split(";", 1)[0]
            if "=" in pair:
                k, v = pair.split("=", 1)
                jar[k.strip()] = v.strip()
        elif name.lower() == "location":
            location = value
    secrets += [v for v in jar.values() if len(v) >= 3]
    status = int(got.get("status") or 0)
    # An error of its own, one of what stands before it, or an answer that sends on:
    # each can come after the change was made.
    unsure = req["method"] not in READS and (300 <= status < 400 or status >= 500 and status != 501)
    return {"status": status, "ok": 200 <= status < 300, "body": text, "text": shown(text, secrets, path=path),
            "location": shown(location, secrets, limit=200), "cookies": jar, "hidden": secrets, "unknown": unsure,
            "heads": {str(k).lower(): str(v) for k, v in got.get("headers") or []}}


__all__ = ["PLAIN", "READS", "RequestRefused", "answered", "dig", "explicit", "holds", "is_secret", "parse", "redact", "send", "shown", "signed", "slots",
           "touches_network", "words"]
