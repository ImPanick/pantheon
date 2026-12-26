# SPDX-License-Identifier: AGPL-3.0-or-later
"""Named network segments, and a scope the agent cannot reason its way out of.

`P16-16`. The owner's north star includes automating things on *"my network
(even my parallel networks etc)"*, and that is not what the product does. Today
`model_discovery._get_hosts()` returns one flat list — loopback,
`host.docker.internal`, whatever `LLM_HOSTS` says, and every Tailscale peer —
assembled from wherever the container happens to sit. There is no notion of
*which* network a host belongs to, so there is nothing to scope.

Several segments at once is not a bigger scan. A VLAN for printers, a lab
subnet behind a jump host, a second tailnet, the production network: those have
different reachability, different credentials and **different trust**, and
flattening them into one pool means an agent asked to tidy the lab can reach
production. The fix is that a host belongs to a named thing, and a run can be
told which names it may use.

`Law 16` IS NOT IN TENSION WITH THIS. The law is about defaults, not capability:
a network the operator *named* is a network they linked. Nothing is declared out
of the box, and with nothing declared this module changes no behaviour at all —
`network_for()` returns None, no scope is active, and every existing call path
runs exactly as it did.

WHAT THIS IS FOR, AND WHAT IT IS NOT (`D-2026-09-01-03`).

It **directs** the agent. A run told to work on the lab discovers the lab's
machines, is offered the lab's endpoints, and is refused the others on every
connection Pantheon opens on its behalf — model endpoint selection, discovery,
URL fetches, integrations. The failures it prevents are mistakes: a model list
that mixes the lab GPU with the production one, a sweep that wanders onto the
printer VLAN, an agent that helpfully fixes the wrong box. It prevents those
completely.

It is **not an OS-level control**, and is not trying to be. A shell tool running
`curl 10.9.9.9` reaches that address, because the process has a route to it and
no Python function removes a route. That is recorded so people can plan around
it, not as an apology for a missing control: this is an orchestration harness
running on machines the operator owns, and traffic between them is normal.
`P16-20` holds the hard-boundary version for a deployment that genuinely wants
one — most plausibly several people sharing one install — and it is deferred.

`B1475` (`D-2026-10-25-04` §5) opened the two doors this module waited for.
**A task's networks** (`ScheduledTask.networks`) hold its runs to them —
`task_scheduler` enters `scoped_to` around the run — with `OUTSIDE` for *and
the internet*. **A person's own networks** (`src/person_networks.py`, while an
admin has `networks_per_person` on) are declared beside the install's and are
read only inside that person's runs (`bound_person`). Pantheon's own calls are
held only to not crossing into another declared network (`crossing`); the
agent's reach to the strict rule (`host_allowed`).

None of which relaxes the auth boundary. `FORBIDDEN.md` Part 2 stands: *LAN to
LAN is fine* is about traffic between the operator's own machines, never about
who may log in.
"""
import contextlib
import contextvars
import ipaddress
import json
import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set

logger = logging.getLogger(__name__)

# Trust levels. The names are the operator's vocabulary, not ours -- they say
# whether an agent may open connections there at all (`D-2026-10-25-03`):
#
#   * trusted   -- Pantheon's own connections on the agent's behalf (a page
#                  fetch, a `network reach` check) may go there;
#   * untrusted -- the network is listed, so the agent knows it exists, but
#                  Pantheon opens no connection there for the agent.
#
# There was a third level, "limited", the default. Nothing ever made it differ
# from "trusted", so a choice the operator made changed nothing (`B1447`). It
# reads as "trusted" -- exactly what it always did -- and is refused on write
# with a sentence saying so.
#
#   * out-of-band -- `B2790`. Where consoles and management controllers answer:
#                  the way back in when everything else is broken, and so the
#                  highest privilege there is. Closed to every ordinary door as
#                  untrusted is; its one way in is a console a person set up
#                  (`src/consoles.py`). What else closes it is `src/oob.py`.
OOB = "out-of-band"
TRUST_LEVELS = ("untrusted", "trusted", OOB)
#: `B2797`. ANY OF THEM CAN BE KEPT APART: a zone, whatever the person calls it
#: (a DMZ, a lab, a guest network). Nothing crosses its edge but where a line is
#: drawn: `to` names the networks it may start a connection to, `from` those that
#: may start one to it, and `OUTSIDE` stands for everywhere else. `apollo` lets
#: Pantheon's own connections and the workstation's commands in; without it the
#: zone is closed to them as an untrusted network is. `src/zones.py` holds plans
#: and changes to the lines.
#: The levels nothing ordinary connects to.
CLOSED_TRUST = ("untrusted", OOB)
DEFAULT_TRUST = "trusted"
RETIRED_TRUST = {"limited": "trusted"}

#: `B1475`. The scope name that admits every host in no declared network —
#: a task's *"and the internet"*. Reserved: no network may be called it.
OUTSIDE = "internet"

# The active scope: which declared networks this run may reach. None means "no
# scope in force", which is the shipped state and today's behaviour.
_scope: "contextvars.ContextVar[Optional[frozenset]]" = contextvars.ContextVar(
    "pantheon_network_scope", default=None)


class NetworkScopeViolation(Exception):
    """Raised when something inside a scope reaches for a host outside it.

    An exception, not a False return. A caller that forgets to check a boolean
    gets the reach it should not have had; a caller that forgets to catch this
    gets a loud failure in a test.
    """


class Network:
    """One named segment: what is in it, how far it is trusted."""

    __slots__ = ("name", "hosts", "cidrs", "trust", "enabled", "notes", "person", "apart", "to", "of", "apollo",
                 "things", "at")

    def __init__(self, name: str, hosts: Sequence[str] = (),
                 cidrs: Sequence[str] = (), trust: str = DEFAULT_TRUST,
                 enabled: bool = True, notes: str = "", person: bool = False, apart: bool = False, to: Sequence[str] = (),
                 of: Sequence[str] = (), apollo: bool = False, things: Sequence[str] = (), at: Any = None) -> None:
        self.name = str(name).strip()
        self.hosts = [str(h).strip().lower() for h in hosts if str(h).strip()]
        self.cidrs = []
        for raw in cidrs:
            try:
                self.cidrs.append(ipaddress.ip_network(str(raw).strip(), strict=False))
            except ValueError:
                logger.warning("network %r: ignoring unparseable CIDR %r", name, raw)
        trust = RETIRED_TRUST.get(trust, trust)
        self.trust = trust if trust in TRUST_LEVELS else DEFAULT_TRUST
        self.enabled = bool(enabled)
        self.notes = str(notes or "")
        # `B1475`. The run's own person declared it (`src/person_networks.py`),
        # rather than an admin for everyone.
        self.person = bool(person)
        # `B2797`. The zone: `of` is the stored `from`, a word Python keeps.
        # `things` are entries of the map with no address yet, and `at` where an
        # empty one was drawn.
        self.apart = apart is True
        self.to = [str(n).strip() for n in to or () if str(n).strip()]
        self.of = [str(n).strip() for n in of or () if str(n).strip()]
        self.apollo = apollo is True
        self.things = [str(t) for t in things or ()]
        self.at = at

    @property
    def closed(self) -> bool:
        """Whether nothing ordinary of Pantheon's connects there."""
        return self.trust in CLOSED_TRUST or (self.apart and not self.apollo)

    def contains(self, host: str) -> bool:
        host = (host or "").strip().lower().strip("[]")
        if not host:
            return False
        if host in self.hosts:
            return True
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            # A name that is not an IP matches only by exact listing. Resolving
            # it here would make membership depend on DNS answered by whichever
            # network we happen to be on -- which is the ambiguity this module
            # exists to remove.
            return False
        return any(ip in cidr for cidr in self.cidrs)

    def as_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "hosts": list(self.hosts),
                "cidrs": [str(c) for c in self.cidrs], "trust": self.trust,
                "enabled": self.enabled, "notes": self.notes, "person": self.person, "apart": self.apart}


def _raw_networks() -> List[Dict[str, Any]]:
    try:
        from src.settings import get_setting
        value = get_setting("networks", [])
    except Exception:
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except Exception:
            logger.warning("networks setting is not valid JSON; ignoring")
            return []
    return value if isinstance(value, list) else []


def bound_person() -> Optional[str]:
    """`B1475`. The person this run acts for — the one binding every tool call
    already carries (`tool_execution.get_tool_person`), not a second one. None
    outside a tool call: model discovery, a route, the scheduler's own work."""
    try:
        from src.tool_execution import get_tool_person
        return get_tool_person()
    except Exception:
        return None


def _person_raw(owner: Optional[str] = None) -> List[Dict[str, Any]]:
    owner = owner or bound_person()
    if not owner:
        return []
    try:
        from src.person_networks import for_run
        return for_run(owner)
    except Exception:
        logger.debug("person networks unavailable", exc_info=True)
        return []


def install_networks(*, include_disabled: bool = False) -> List[Network]:
    """The networks an admin declared for everyone. Read from settings alone, so
    it is safe to ask on the event loop."""
    return _built(_raw_networks(), include_disabled)


def _built(rows, include_disabled: bool, person: bool = False) -> List[Network]:
    out = []
    for raw in rows:
        if not isinstance(raw, dict) or not str(raw.get("name") or "").strip():
            continue
        net = Network(
            name=raw.get("name"),
            hosts=raw.get("hosts") or [],
            cidrs=raw.get("cidrs") or [],
            trust=raw.get("trust") or DEFAULT_TRUST,
            enabled=raw.get("enabled", True),
            notes=raw.get("notes") or "",
            person=person,
            **_zone_fields(raw),
        )
        if net.enabled or include_disabled:
            out.append(net)
    return out


def declared_networks(*, include_disabled: bool = False, owner: Optional[str] = None) -> List[Network]:
    """Every network the operator has named — and, inside a person's run with
    per-person networks on, that person's own after them (`B1475`; the
    install's first, so its names win a tie). Empty out of the box.
    `install_networks` is the install's list alone; `owner` names the person when
    no run is bound (a route checking a task's scope as its owner sees it)."""
    return install_networks(include_disabled=include_disabled) + _built(_person_raw(owner), include_disabled, person=True)


def _zone_fields(raw: Dict[str, Any]) -> Dict[str, Any]:
    names = lambda v: v if isinstance(v, list) else []          # noqa: E731
    return {"apart": raw.get("apart"), "to": names(raw.get("to")), "of": names(raw.get("from")),
            "apollo": raw.get("apollo"), "things": names(raw.get("things")), "at": raw.get("at")}


def network_for(host: str) -> Optional[str]:
    """Which declared network a host belongs to, or None.

    First match wins, and declaration order is therefore meaningful: a narrow
    segment listed before a broad one keeps its own name. That is stated rather
    than sorted for the operator, because "most specific wins" quietly reorders
    what someone wrote and the surprise lands later.
    """
    for net in declared_networks():
        if net.contains(host):
            return net.name
    return None


def untrusted_network_of(*hosts: str) -> Optional[str]:
    """The name of the declared network any of `hosts` is in that is closed
    (untrusted, or `B2790` out-of-band), else None. What Pantheon's own agent-side connections (`outbound_fetch`, the
    `network` tool) consult before opening one (`D-2026-10-25-03`). Pass the
    name and the addresses it resolved to, so a name that is not listed but
    lands in an untrusted CIDR is still caught."""
    nets = [n for n in declared_networks() if n.closed]
    for host in hosts:
        for net in nets:
            if net.contains(str(host)):
                return net.name
    return None


def oob_networks() -> List[Network]:
    """`B2790`. The out-of-band networks an admin declared. Never a person's
    own: they close every shell on the install (`src/oob.py`)."""
    return [n for n in install_networks() if n.trust == OOB]


def closed_ranges() -> List[str]:
    """`B2791`. Every range and listed address of the out-of-band networks and of
    the zones Apollo is not let into (`B2797`), for the kernel to hold
    (`workstation/netrules.clean_closed`). An admin's alone: the kernel holds
    them for everyone."""
    from workstation.netrules import clean_closed
    return clean_closed(_closed_of(install_networks()))


def _closed_of(nets: Iterable[Network]) -> List[str]:
    out: List[str] = []
    for net in (n for n in nets if n.trust == OOB or (n.apart and not n.apollo)):
        out += [str(c) for c in net.cidrs]
        for host in net.hosts:
            with contextlib.suppress(ValueError):
                out.append(str(ipaddress.ip_network(host.strip("[]"))))
    return out


def oob_network_of(*hosts: str) -> Optional[str]:
    """The out-of-band network any of `hosts` is in, whatever other network
    lists it first."""
    nets = oob_networks()
    return next((n.name for h in hosts for n in nets if n.contains(str(h))), None)


def untrusted_ranges() -> List[Dict[str, Any]]:
    """Every closed network's CIDRs, as `[{"name", "cidrs"}]` — what the
    workstation's `reach` is handed as `deny`, so a name that resolves *there*
    into an untrusted range is refused before it connects."""
    return [{"name": n.name, "cidrs": [str(c) for c in n.cidrs]}
            for n in declared_networks() if n.closed and n.cidrs]


def untrusted_refusal(host: str, *addresses: str) -> Optional[str]:
    """A sentence when `host` (or what it resolved to) is in an untrusted
    network, else None."""
    managed = oob_network_of(host, *addresses)
    if managed:
        return (f"{host} is in “{managed}”, an out-of-band network: consoles and management controllers, the "
                "highest privilege here. Nothing connects there but a console a person set up on the Network page.")
    name = untrusted_network_of(host, *addresses)
    if not name:
        return None
    if any(n.name == name and n.apart and n.trust not in CLOSED_TRUST for n in declared_networks()):
        return (f"{host} is in “{name}”, a zone kept apart, and Apollo is not let in there. The person can let it in: "
                f"choose “{name}” on the Network page and turn on “Apollo may go there”.")
    return (f"{host} is in network “{name}”, which is marked untrusted, so Pantheon doesn't "
            "open connections there for the agent. The person can change its trust in "
            "Settings → Networks.")


def current_scope() -> Optional[Set[str]]:
    scope = _scope.get()
    return set(scope) if scope is not None else None


@contextlib.contextmanager
def scoped_to(names: Optional[Iterable[str]]):
    """Restrict this run to the named networks. `None` lifts the restriction.

    A ContextVar, so it follows an async task and concurrent runs cannot read
    each other's scope. Restoring the previous value on exit rather than
    clearing it means nesting narrows and never widens -- a scope that could be
    widened from inside is not a scope.
    """
    if names is None:
        token = _scope.set(None)
    else:
        requested = frozenset(str(n).strip() for n in names if str(n).strip())
        existing = _scope.get()
        token = _scope.set(requested if existing is None else (requested & existing))
    try:
        yield current_scope()
    finally:
        _scope.reset(token)


def scope_names(stored: Any) -> Optional[List[str]]:
    """`B1475`. A task's stored `networks` — a JSON list of names — as the
    scope its runs are held to, or None for none. A value that will not read
    is a scope of nothing, said once: it was written through `check_scope`,
    so it is damage, and a damaged boundary closes rather than opens."""
    if stored in (None, "", "[]", []):
        return None
    value = stored
    if isinstance(stored, str):
        try:
            value = json.loads(stored)
        except ValueError:
            value = None
    if not isinstance(value, list):
        logger.warning("a task's network scope is unreadable (%r); its runs reach no network", stored)
        return []
    return [str(n).strip() for n in value if str(n).strip()]


def check_scope(value: Any, owner: Optional[str]) -> tuple:
    """`(names or None, problems)` for a scope a task is being given: each
    name is a network `owner` can see — the install's, and their own — or
    `OUTSIDE`. Nothing picked is no scope."""
    if value in (None, "", []):
        return None, []
    if isinstance(value, str):
        value = [v for v in re.split(r"[\s,]+", value) if v]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        return None, ["networks is a list of network names."]
    known = {n.name.lower(): n.name for n in declared_networks(include_disabled=True, owner=owner)}
    names, problems = [], []
    for raw in value:
        name = raw.strip()
        if not name:
            continue
        if name.lower() == OUTSIDE:
            name = OUTSIDE
        elif name.lower() in known:
            name = known[name.lower()]
        else:
            problems.append(f"There is no network “{name[:80]}”. "
                            + (f"The networks you can pick are: {', '.join(sorted(known.values()))}."
                               if known else "None are declared; add one in Settings → Networks."))
            continue
        if name not in names:
            names.append(name)
    if not problems and not names:
        return None, []
    return names, problems


def host_allowed(host: str) -> bool:
    """May this run reach `host`?

    With no scope in force -- the shipped state -- everything is allowed and
    this module is invisible. Inside a scope the rule is deliberately strict:
    a host that belongs to no declared network is **refused**, not waved
    through. "I could not classify it" is not a reason to permit reach; the
    operator who named two segments and asked for one of them did not mean
    "and also anything I forgot to describe". Unless they said so: `OUTSIDE`
    in the scope (`B1475`, a task's *and the internet*) admits every host in
    no declared network, and still none in a declared one outside the scope.
    """
    scope = _scope.get()
    if scope is None:
        return True
    name = network_for(host)
    if name is None:
        return OUTSIDE in scope
    return name in scope


def crossing(host: str) -> Optional[str]:
    """The declared network `host` is in when a scope is in force and that
    network is not in it, else None. The question every paced call is asked
    (`rate_limiter`), Pantheon's own included: a run scoped to the lab does not
    talk to a model or a service in production. A host in no declared network
    — the workstation, a model's public API — is not a crossing; whether the
    *agent* may reach one is `host_allowed`'s stricter question."""
    scope = _scope.get()
    if scope is None:
        return None
    name = network_for(host)
    return name if name is not None and name not in scope else None


def require_same_segment(host: str, *, what: str = "connection") -> None:
    """Refuse a host in a declared network outside this run's scope."""
    name = crossing(host)
    if name is None:
        return
    raise NetworkScopeViolation(
        f"{what} to {host!r} refused: it is in network {name!r}, and this run is "
        f"scoped to {sorted(current_scope() or [])}.")


def require_host(host: str, *, what: str = "connection") -> None:
    """Refuse an out-of-scope host, loudly and with the reason."""
    if host_allowed(host):
        return
    scope = current_scope()
    name = network_for(host)
    where = f"network {name!r}" if name else "no declared network"
    raise NetworkScopeViolation(
        f"{what} to {host!r} refused: it is in {where}, and this run is scoped "
        f"to {sorted(scope or [])}."
    )


def hosts_in_scope() -> Optional[List[str]]:
    """Every explicitly listed host of the in-scope networks, or None.

    Used by discovery to scan the right segments. CIDRs are deliberately not
    expanded: a /16 is 65,536 addresses, and turning a declaration into a sweep
    is how a "scan my networks" feature becomes a port scanner someone's IDS
    reports. CIDRs classify; listed hosts are scanned.
    """
    scope = _scope.get()
    nets = declared_networks()
    if scope is not None:
        nets = [n for n in nets if n.name in scope]
    elif not nets:
        return None
    out: List[str] = []
    for net in nets:
        # `B1460`: an untrusted network is listed, never connected to — and
        # discovery's probe is a connection. Its hosts are not probed.
        if net.closed:
            continue
        for host in net.hosts:
            if host not in out:
                out.append(host)
    return out


def _zone_problems(where: str, name: str, raw: Dict[str, Any], cidrs: List[Any]) -> List[str]:
    """`B2797`. What is wrong with a zone's own fields. A line to a network that
    is not there is no problem: it lets nothing through."""
    out = [f"{where}: {key} must be true or false." for key in ("apart", "apollo")
           if key in raw and not isinstance(raw[key], bool)]
    out += [f"{where}: {key} must be a list of names." for key in ("to", "from", "things")
            if key in raw and not (isinstance(raw[key], list) and all(isinstance(n, str) for n in raw[key]))]
    at = raw.get("at")
    if at is not None and not (isinstance(at, list) and len(at) == 2 and all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) < 1e7 for v in at)):
        out.append(f"{where}: at is where it is drawn, two numbers.")
    if raw.get("apart") is True and raw.get("trust") != OOB:
        out += [f"{where}: {r} is too wide to keep apart: it holds nearly everything. Give the range the zone is in."
                for r in _ranges(cidrs) if _too_wide(r)]
    return out


def _ranges(cidrs: Iterable[Any]) -> List[Any]:
    out = []
    for cidr in cidrs:
        with contextlib.suppress(ValueError):
            out.append(ipaddress.ip_network(str(cidr).strip(), strict=False))
    return out


def _too_wide(r: Any) -> bool:
    return r.prefixlen < (8 if r.version == 4 else 32) or r.is_loopback or r.overlaps(
        ipaddress.ip_network("127.0.0.0/8" if r.version == 4 else "::1/128"))


def _oob_ranges_problems(where: str, cidrs: List[Any]) -> List[str]:
    """`B2791`. An out-of-band network is closed in the kernel by its ranges, so
    it names some, and none of them is where Pantheon itself lives."""
    ranges = _ranges(cidrs)
    if not ranges:
        return [f"{where}: an out-of-band network needs its address range, such as 192.0.2.0/24. A name alone can't "
                "be closed to every shell."]
    return [f"{where}: {r} is too wide to be an out-of-band network. Give the range your consoles and management "
            "controllers are in." for r in ranges if _too_wide(r)]


def validate_networks(value: Any, *, install: bool = True) -> List[str]:
    """Problems with a proposed `networks` value, as sentences an operator reads.

    `P17-09`. **Lenient on read, strict on write, and the asymmetry is the
    point.** `Network.__init__` drops an unparseable CIDR with a `logger.warning`
    and coerces an unknown trust level to the default, which is right when
    loading a file that already exists — a typo in one entry must not take the
    other four down with it, and `Law 1` says a file that loaded yesterday loads
    today. It is exactly wrong at the moment somebody is *writing* the value: the
    warning goes to a log nobody is watching, the operator gets a 200 with their
    own text echoed back, and the network they declared quietly classifies
    nothing. That is `B63` and `P16-19`'s defect wearing a third set of clothes.

    So this runs only at the write boundary and it never mutates. It returns
    every problem rather than the first, because a form that reports one typo per
    round trip is a form people give up on.

    `install`: the list everyone shares, whose closed ranges the kernel holds
    (`closed_ranges`), and it holds only so many.
    """
    problems: List[str] = []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except Exception:
            return ["networks must be a list of objects, or JSON text that parses to one."]
    if not isinstance(value, list):
        return [f"networks must be a list, not {type(value).__name__}."]

    seen: Set[str] = set()
    for i, raw in enumerate(value):
        where = f"entry {i + 1}"
        if not isinstance(raw, dict):
            problems.append(f"{where} is a {type(raw).__name__}, not an object.")
            continue
        name = str(raw.get("name") or "").strip()
        if not name:
            problems.append(f"{where} has no name. A network is addressed by name, so it needs one.")
        elif name.lower() == OUTSIDE:
            problems.append(
                f"{name!r} is the name a run's scope uses for every address in no "
                f"declared network. Name this network something else.")
        elif name.lower() in seen:
            # `network_for` returns the FIRST match, so a duplicate name means
            # one of the two is unreachable and nothing says which.
            problems.append(
                f"{where} repeats the name {name!r}. The first match wins, so the "
                f"second one would never be selected.")
        else:
            seen.add(name.lower())
            where = f"{name!r}"

        cidrs = raw.get("cidrs") or []
        hosts = raw.get("hosts") or []
        if not isinstance(cidrs, list):
            problems.append(f"{where}: cidrs must be a list.")
            cidrs = []
        if not isinstance(hosts, list):
            problems.append(f"{where}: hosts must be a list.")
            hosts = []
        for cidr in cidrs:
            try:
                ipaddress.ip_network(str(cidr).strip(), strict=False)
            except ValueError as e:
                problems.append(f"{where}: {str(cidr)!r} is not a valid CIDR ({e}).")
        for host in hosts:
            if not str(host).strip():
                problems.append(f"{where}: an empty host does nothing; remove it.")
        problems += _zone_problems(where, name, raw, cidrs)
        if not cidrs and not hosts and "at" not in raw:         # one drawn on the map may be empty for now
            # An empty network is not an error the loader would notice, and it
            # matches nothing — so a run scoped to it refuses everything, which
            # looks exactly like a bug in whatever was being scoped.
            problems.append(
                f"{where} lists no cidrs and no hosts, so it matches nothing and "
                f"a run scoped to it would refuse every address.")

        trust = raw.get("trust")
        if trust == OOB:
            problems += _oob_ranges_problems(where, cidrs)
        if trust in RETIRED_TRUST:
            problems.append(
                f"{where}: trust {trust!r} was retired — it always behaved as "
                f"{RETIRED_TRUST[trust]!r}. Use one of {', '.join(TRUST_LEVELS)}.")
        elif trust is not None and trust not in TRUST_LEVELS:
            problems.append(
                f"{where}: trust {trust!r} is not one of {', '.join(TRUST_LEVELS)}.")
        enabled = raw.get("enabled", True)
        if not isinstance(enabled, bool):
            problems.append(f"{where}: enabled must be true or false.")
    if install and not problems:
        from workstation.netrules import CLOSED_MAX
        many = len(_closed_of(_built(value, False)))
        if many > CLOSED_MAX:
            problems.append(f"The networks closed to Apollo hold {many} ranges and single addresses, and {CLOSED_MAX} can be kept "
                            "closed. Give one of them its range, such as 192.0.2.0/24, in place of its addresses.")
    return problems


def matches_for(value: Any, probe: str) -> Optional[str]:
    """Which of a *proposed* network list would claim `probe`, without saving it.

    So the panel can answer "does 192.168.1.71 land in the network I just typed"
    before the operator commits to it. `network_for` reads the saved setting;
    this reads what is on screen.
    """
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except Exception:
            return None
    if not isinstance(value, list):
        return None
    for raw in value:
        if not isinstance(raw, dict) or not str(raw.get("name") or "").strip():
            continue
        net = Network(name=raw.get("name"), hosts=raw.get("hosts") or [],
                      cidrs=raw.get("cidrs") or [], trust=raw.get("trust") or DEFAULT_TRUST,
                      enabled=raw.get("enabled", True))
        if net.contains(probe):
            return net.name
    return None


def summary() -> Dict[str, Any]:
    """What is declared and what is in force. For diagnostics and the UI."""
    nets = declared_networks(include_disabled=True)
    return {
        "networks": [n.as_dict() for n in nets],
        "declared": len(nets),
        "enabled": sum(1 for n in nets if n.enabled),
        "scope": sorted(current_scope() or []) if current_scope() is not None else None,
    }
