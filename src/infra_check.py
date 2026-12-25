# SPDX-License-Identifier: AGPL-3.0-or-later
"""Does a named thing on the person's map answer, and what does it say.
`B2721`.

The owner, 2026-12-24: *"So the user can be like 'go into proxmox and see that
arcane is good'"*. A check says what was tried and what came back, never more:

  1. **The port.** One connection, from where the person's shell runs (their
     workstation; this machine only for a person `bash` is not blocked for, the
     rule `connections test` has). The address is the map's, never the model's.
     An untrusted network, a network outside the run's scope, loopback and
     link-local are refused, before the connection and after the name resolves.
  2. **The page,** when the port opens and it is not marked as something else:
     https, then http, on the address the port was checked at (`--resolve`, so
     a name cannot move in between), following a redirect only on that same
     address and port. The status, the title, whether the certificate is signed
     by an authority that machine knows.
  3. **Its health page,** when the person named one, or one of
     `HEALTH_PATHS` answers in the shape health pages have. A page that is up
     while its own health page says it is not is not *up*.

A UDP service has no handshake to try, so it is said not to be checked, and
what it runs in is checked in its place.

What a service says about itself is that service's text: it is cut short,
cleaned and quoted, and the tool that shows it to a model marks the result as
outside content (`tool_capabilities`).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shlex
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urljoin, urlsplit

from src import infra as I

logger = logging.getLogger(__name__)

STATES = ("up", "error", "down", "blocked")
HEALTH_PATHS = ("/api/health", "/health", "/healthz")
#: Asked of a machine with no port of its own: any answer, a refusal included,
#: is a machine that is on.
ALIVE_PORTS = (22, 80, 443, 445, 3389, 53)
AT_ONCE = 6
CHECK_MAX = 60
PORT_TIMEOUT_MS = 3000
PAGE_SECONDS = 8
BODY_MAX = 40_000
SAYS_MAX = 80
#: curl's exit codes for "something is there and it is not this": a TLS
#: handshake that failed, an empty reply, a broken one.
_NOT_THIS_SCHEME = (1, 4, 35, 52, 56)
NEVER = {"name": "loopback and link-local addresses", "cidrs": list(I.NEVER_CIDRS)}


def _now() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds") + "Z"


def _quoted(text: Any) -> str:
    """A service's own words, safe to put in a sentence."""
    words = " ".join(re.sub(r"[\x00-\x1f\x7f<>`“”]", " ", str(text or "")).split())
    return words[:SAYS_MAX] + ("…" if len(words) > SAYS_MAX else "")


# ── where from ───────────────────────────────────────────────────────────────

class From:
    """The machine a check runs on, opened once for all of them."""

    def __init__(self, owner: Optional[str], station_workspace: Optional[str] = None):
        from src.agent_tools.git_tools import _Place
        self.owner = owner
        self.place = _Place(owner, station_workspace)
        self.mapped: Dict[str, str] = {}

    async def open(self) -> Optional[str]:
        """A sentence when nothing can be checked, or None."""
        from src.agent_tools.network_tools import lan_reach_on
        if not lan_reach_on():
            return ("Reaching the local network is turned off on this install. An admin turns it on in "
                    "Settings → Workstation (“Agents may reach the local network”).")
        refused = await self.place.open()
        if refused is not None:
            return str(refused.get("error") or "Your workstation did not answer.")
        if not self.place.in_workstation:
            from src.tool_security import blocked_tools_for_owner
            if "bash" in await asyncio.to_thread(blocked_tools_for_owner, self.owner):
                return ("Checks run from your workstation, and this account has none turned on. Ask an "
                        "admin for one.")
        self.mapped = await asyncio.to_thread(self._mapped)
        return None

    def _mapped(self) -> Dict[str, str]:
        """The names the person mapped to an address for their logins
        (`P27-04`), so the map finds what their browser finds."""
        from core.database import SessionLocal
        from src import vault as V
        db = SessionLocal()
        try:
            return {n: a for r in V._rows(db, V.account(self.owner)) for n, a in V.mapped(r).items()}
        finally:
            db.close()

    @property
    def words(self) -> str:
        return "your workstation" if self.place.in_workstation else "Pantheon's own machine"

    async def reach(self, host: str, port: int) -> Dict[str, Any]:
        """One connection: `{result, address, took_ms, via_gateway}`, or
        `{refused: sentence}` for one that was not made."""
        from src import networks as N
        fields = {"host": self.mapped.get(host, host), "port": port, "timeout_ms": PORT_TIMEOUT_MS,
                  "deny": N.untrusted_ranges() + [NEVER]}
        if self.place.in_workstation:
            from src.workstation_client import WorkstationError
            try:
                return await self.place.client.network(self.place.account, "reach", **fields) or {}
            except WorkstationError as e:
                return {"refused": e.message}
        from workstation import netcheck
        try:
            return await asyncio.to_thread(netcheck.reach, fields)
        except netcheck.NetCheckError as e:
            return {"refused": e.message}

    async def page(self, url: str, address: str) -> Dict[str, Any]:
        """`{exit, status, headers, body, signed}` for one GET of `url`, sent to
        `address` whatever the name in it says now."""
        parts = urlsplit(url)
        port = parts.port or (443 if parts.scheme == "https" else 80)
        at = f"[{address}]" if ":" in address else address
        command = " ".join([
            "set -o pipefail;", "curl -sS -k -i --noproxy '*'", f"--max-time {PAGE_SECONDS}",
            "--resolve", shlex.quote(f"{parts.hostname}:{port}:{at}"),
            "-H 'User-Agent: Pantheon'", "-w '%{stderr}@@%{ssl_verify_result}@@'", shlex.quote(url),
            f"| head -c {BODY_MAX}"])
        r = await self.place.run(command, self.place.base(), {}, PAGE_SECONDS + 4.0)
        out: Dict[str, Any] = {"exit": r.get("exit_code"), "status": None, "headers": {}, "body": "",
                               "signed": "@@0@@" in (r.get("stderr") or "")}
        text = r.get("stdout") or ""
        while text.startswith("HTTP/"):
            head, _, rest = text.replace("\r\n", "\n").partition("\n\n")
            lines = head.split("\n")
            code = lines[0].split()[1:2]
            out["status"] = int(code[0]) if code and code[0].isdigit() else None
            out["headers"] = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:])}
            text = rest
            if out["status"] != 100:
                break
        out["body"] = text
        return out


# ── one thing ────────────────────────────────────────────────────────────────

def _blocked(entry: Dict[str, Any]) -> Optional[str]:
    """Why this run may not connect to it, or None: the same questions the
    `network` tool asks, by the address the map has."""
    from src.agent_tools.network_tools import _refusal
    return _refusal(entry["at"])


def _title(body: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", body, re.I | re.S)
    if not m:
        return ""
    from html import unescape
    return _quoted(unescape(m.group(1)))


_GOOD = {"ok", "up", "healthy", "pass", "passing", "alive", "pong", "ready", "running", "true"}
_BAD = {"down", "unhealthy", "fail", "failed", "failing", "error", "critical", "degraded", "false", "not ok"}


def health_says(page: Dict[str, Any]) -> Optional[Tuple[bool, str]]:
    """`(well, its words)` when a page reads as a health page, else None. A
    web app answers 200 with its own page at any path, so a page counts only
    when what it says is one of the words a health page uses."""
    body = page["body"].strip()
    if not body or len(body) > 4000 or "html" in page["headers"].get("content-type", "") or body.startswith("<"):
        return None
    try:
        value = json.loads(body)
    except ValueError:
        value = body
    if isinstance(value, dict):
        low = {str(k).lower(): v for k, v in value.items()}
        value = next((low[k] for k in ("status", "health", "healthy", "state", "ok") if k in low), None)
    if not isinstance(value, (str, bool)):
        return None
    word = str(value).strip().strip('".!').lower()
    if word in _GOOD:
        return True, _quoted(body)
    return (False, _quoted(body)) if word in _BAD else None


async def _follow(place: From, url: str, address: str) -> Dict[str, Any]:
    """The page at `url`, and where it sends a browser on the same address."""
    page = await place.page(url, address)
    for _ in range(2):
        to = page["headers"].get("location") if page["status"] in (301, 302, 303, 307, 308) else None
        there = urljoin(url, to) if to else ""
        if not there or urlsplit(there).netloc != urlsplit(url).netloc or urlsplit(there).scheme != urlsplit(url).scheme:
            break
        url = there
        page = await place.page(url, address)
    return page


async def _look_at_page(place: From, entry: Dict[str, Any], address: str) -> Dict[str, Any]:
    """`{state, scheme, said}` for something whose port opened."""
    seen = (entry.get("seen") or {}).get("scheme")
    schemes = [entry["scheme"]] if entry["scheme"] else (["http", "https"] if seen == "http" else ["https", "http"])
    host = f"[{entry['at']}]" if ":" in entry["at"] else entry["at"]
    for scheme in schemes:
        base = f"{scheme}://{host}:{entry['port']}"
        page = await _follow(place, base + (entry["path"] or "/"), address)
        if page["status"] is None:
            if page["exit"] in _NOT_THIS_SCHEME and scheme != schemes[-1]:
                continue
            if entry["scheme"] in ("https", "http"):
                return {"state": "error", "scheme": scheme,
                        "said": f"The port is open, but it did not answer as {scheme}."}
            return {"state": "up", "scheme": "tcp",
                    "said": "The port is open. It is not a web page, so nothing more was asked."}
        cert = "" if scheme != "https" or page["signed"] else " Its certificate is not signed by an authority " \
                                                              "this machine knows."
        status, title = page["status"], _title(page["body"])
        named = f", titled “{title}”" if title else ""
        if entry["path"]:
            well = health_says(page)
            if status >= 400 and status not in (401, 403) or (well and not well[0]):
                return {"state": "error", "scheme": scheme,
                        "said": f"{entry['path']} answered HTTP {status}"
                                + (f" and says “{well[1]}”." if well else f"{named}.") + cert}
            return {"state": "up", "scheme": scheme, "said": f"{entry['path']} answered HTTP {status}"
                    + (f" and says “{well[1]}”." if well else f"{named}.") + cert}
        if status >= 500:
            return {"state": "error", "scheme": scheme,
                    "said": f"It answered with an error, HTTP {status}{named}.{cert}"}
        said = f"Its page answered HTTP {status}{named}."
        if status in (401, 403):
            said = f"It answered and asks for a sign-in (HTTP {status}{named})."
        for path in HEALTH_PATHS:
            health = await place.page(base + path, address)
            well = health_says(health) if health["status"] in (200, 503) else None
            if well:
                return {"state": "up" if well[0] else "error", "scheme": scheme,
                        "said": f"{said} Its health page ({path}) says “{well[1]}”.{cert}"}
        return {"state": "up", "scheme": scheme, "said": said + cert}
    return {"state": "up", "scheme": "tcp", "said": "The port is open."}


async def _one(place: From, entry: Dict[str, Any]) -> Dict[str, Any]:
    found = {"id": entry["id"], "name": entry["name"], "at": _now(), "from": place.words, "scheme": ""}
    where = entry["at"] + (f":{entry['port']}" if entry["port"] else "")
    if not entry["at"]:
        return {**found, "state": "blocked", "said": "It has no address on the map, so it was not checked."}
    refused = _blocked(entry)
    if refused:
        return {**found, "state": "blocked", "said": f"Not checked. {refused}"}
    if entry["scheme"] == "udp":
        return {**found, "state": "blocked", "scheme": "udp",
                "said": f"{where} is a UDP service, which does not say whether it is there, so it was not checked."}
    ports = [entry["port"]] if entry["port"] else list(ALIVE_PORTS)
    answers = await asyncio.gather(*(place.reach(entry["at"], p) for p in ports))
    if answers[0].get("refused"):
        return {**found, "state": "blocked", "said": f"Not checked. {answers[0]['refused']}"}
    answer = next((a for a in answers if a.get("result") in ("connected", "refused")), answers[0])
    result = answer.get("result")
    if not entry["port"]:
        if result in ("connected", "refused"):
            return {**found, "state": "up", "said": f"{where} is on: it answered on port {answer.get('port')}. "
                                                    "No port is on the map for it, so nothing more was asked."}
        return {**found, "state": "down", "said": f"{where} did not answer on ports "
                                                  f"{', '.join(map(str, ALIVE_PORTS))}. It may be off, or a "
                                                  "firewall may drop the traffic."}
    if result == "refused":
        return {**found, "state": "down", "said": f"{where} refused the connection: the machine is on, and "
                                                  "nothing is listening on that port."}
    if result != "connected":
        gateway = " The way there goes through your gateway, so a firewall rule is worth a look." \
            if answer.get("via_gateway") else ""
        return {**found, "state": "down", "said": f"{where} did not answer within "
                                                  f"{PORT_TIMEOUT_MS // 1000} seconds.{gateway}"}
    if entry["scheme"] == "tcp":
        return {**found, "state": "up", "scheme": "tcp",
                "said": f"{where} is open ({answer.get('took_ms')} ms). It is not a web page, so nothing "
                        "more was asked."}
    page = await _look_at_page(place, entry, str(answer.get("address") or entry["at"]))
    return {**found, **page, "said": f"{where} is open. {page['said']}"}


# ── a name, or everything ────────────────────────────────────────────────────

def _picked(whole: List[Dict[str, Any]], ref: Any) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    """`(the thing asked about, what to check)`: a name is it and what it runs
    inside; a machine with nothing of its own to ask is what is inside it too;
    no name is everything that has a port, or an address and nothing inside."""
    by_id = {e["id"]: e for e in whole}
    if ref in (None, ""):
        full = {e["inside"] for e in whole if e["inside"]}
        return None, [e for e in whole if e["at"] and (e["port"] or e["id"] not in full)]
    text = str(ref).strip()
    target = by_id.get(text) or next((e for e in whole if I.key_of(e["name"]) == I.key_of(text)), None)
    if target is None:
        names = ", ".join(f"“{e['name']}”" for e in whole[:30])
        raise I.InfraRefused(f"Nothing on the map is called “{text[:I.NAME_MAX]}”."
                             + (f" It has {names}." if names else " Nothing is on it yet."), 404)
    out, at = [target], target
    while at["inside"] and len(out) < I.DEPTH_MAX:
        at = by_id[at["inside"]]
        if at["at"] and (at["at"], at["port"]) != (target["at"], target["port"]):
            out.append(at)
    if not target["port"]:
        front = [target["id"]]
        while front:
            front = [e["id"] for e in whole if e["inside"] in front and e not in out and (out.append(e) or True)]
    return target, out


async def check(owner: Optional[str], ref: Any = None, *, admin: bool = False,
                station_workspace: Optional[str] = None) -> Dict[str, Any]:
    """`{target, found: [...], from}`: the thing asked about first, then what
    it runs inside, or everything. What was found is kept on the map."""
    from core.database import SessionLocal

    def _read():
        db = SessionLocal()
        try:
            return I.entries(db, owner, admin=admin)
        finally:
            db.close()

    def _keep(found: Iterable[Dict[str, Any]]):
        db = SessionLocal()
        try:
            I.note_seen(db, owner, {f["id"]: {k: f[k] for k in ("state", "said", "scheme", "at", "from")}
                                    for f in found})
        finally:
            db.close()

    target, todo = _picked(await asyncio.to_thread(_read), ref)
    left = max(0, len(todo) - CHECK_MAX)
    todo = todo[:CHECK_MAX]
    if not todo:
        raise I.InfraRefused("Nothing on the map has an address to check yet.", 404)
    place = From(owner, station_workspace)
    problem = await place.open()
    if problem:
        raise I.InfraRefused(problem, 409)
    gate = asyncio.Semaphore(AT_ONCE)

    async def _held(entry):
        async with gate:
            try:
                return await _one(place, entry)
            except Exception as e:  # noqa: BLE001 — one that broke says so; the rest are still checked
                logger.warning("infra: checking an entry failed: %s", e, exc_info=True)
                return {"id": entry["id"], "name": entry["name"], "at": _now(), "from": place.words,
                        "scheme": "", "state": "blocked", "said": "The check itself failed, so this is unknown."}

    found = list(await asyncio.gather(*(_held(e) for e in todo)))
    await asyncio.to_thread(_keep, found)
    return {"target": target["id"] if target else None, "found": found, "from": place.words, "left": left}


def verdict(name: str, state: str) -> str:
    return {"up": f"“{name}” is up.", "error": f"“{name}” answers, but something is wrong.",
            "down": f"“{name}” does not answer.", "blocked": f"“{name}” was not checked."}[state]


__all__ = ["CHECK_MAX", "From", "HEALTH_PATHS", "STATES", "check", "health_says", "verdict"]
