# SPDX-License-Identifier: AGPL-3.0-or-later
"""Route the person's own words to the saved Network or to the workstation.

No storage, privileges or effects here. Recompute from the current words and
the caller's already-visible names every turn, including on a correction.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_MAP = re.compile(
    r"\b(?:network\s+(?:map|build[ -]?out|topology|inventory|page|diagram|drawing|devices?)"
    r"|(?:saved|declared|drawn|mapped)\s+(?:devices?|hosts?|machines?|nodes?|network|inventory)"
    r"|(?:saved|drew|mapped|added)\s+(?:in|on|to)\s+(?:(?:my|the)\s+)?network"
    r"|(?:in|on|from)\s+(?:my|our)\s+network|(?:my|our)\s+(?:home\s?lab|infra(?:structure)?)"
    r"|(?:use|using|show|review|check|open|try|look|looking)\s+(?:[\w-]+\s+){0,4}"
    r"[‘“'\x22\x60](?:infra(?:structure)?|network)(?=[’”'\x22\x60])"
    r"|(?:use|using|show|review|list|check|open|wording|term|called)\s+(?:the\s+)?[‘’'\x22\x60]?infra(?:structure)?"
    r"|(?:show|list|inspect|review|view|open)\s+(?:my|our)\s+network(?=[\W_]*$)"
    r"|^[\W_]*(?:infra(?:structure)?|(?:my\s+)?network)(?=[\W_]*$))\b",
    re.I,
)
_WEB = re.compile(
    r"https?://|\b(?:web|internet|online|browse|google|news|weather|forecast|public|website|pricing"
    r"|documentation|release notes|latest|exchange rate|wikipedia|tutorial|examples?|as code)\b",
    re.I,
)
_STATION = re.compile(
    r"\b(?:workstation|interfaces?|loopback|adapter"
    r"|ping|traceroute|from (?:the |my )?vm|network tool)\b",
    re.I,
)
_REACH = re.compile(r"\b(?:reach|reachability|connectivity)\b", re.I)
_UPTIME = re.compile(r"\b(?:up[ -]?time|how long (?:has|have) .{1,100} been (?:running|up))\b", re.I)
_STATUS = re.compile(r"\b(?:health|status|read[ -]?only|is .{1,100} (?:up|down|reachable))\b", re.I)
_CHANGES = re.compile(
    r"\b(?:upgrade|update|install|patch|apply|fix|restart|reboot|shutdown|start|stop|deploy"
    r"|configure|add|remove|delete|create|edit|move|restore|rollback|set up|set|enable|disable"
    r"|change (?:the|my|our|its))\b",
    re.I,
)
_DIRECT = re.compile(
    r"\b(?:up[ -]?time\s+(?:of|on|for)\s+|how long (?:has|have) .{1,100} been (?:running|up))\b", re.I
)
_FLEET = re.compile(r"\b(?:all|every|each|fleet|both)\b", re.I)
_PUBLIC_NAME = re.compile(r"\b\w[\w-]*\.[a-z]{2,}\b", re.I)


def local_lookup(words: str, *, matched: bool = False) -> bool:
    """Disambiguate only incidental search wording. A public source wins."""
    if _WEB.search(words) or _STATION.search(words) or _PUBLIC_NAME.search(words):
        return False
    if re.search(r"\bsearch\s+(?:the\s+)?(?:web|internet|online|for)\b", words, re.I):
        return False
    return bool(
        _MAP.search(words)
        or matched
        and re.search(r"\b(?:current\s+(?:up[ -]?time|state|status|health)|look\s*up)\b", words, re.I)
    )


@dataclass(frozen=True)
class NetworkTurn:
    inventory: bool = False
    diagnostic: str = ""
    targets: frozenset[str] = frozenset()
    restricted: bool = False
    labels: frozenset[str] = frozenset()
    workstation: bool = False
    hidden: bool = False

    def substitutes(self, mcp_names=()) -> set[str]:
        """A caller may end only the inventory hold before applying this one."""
        if not self.restricted:
            return set()
        from src.vm_request import BROWSER_MCP_PREFIX

        return {
            "network",
            "computer",
            "agent_browser",
            "bash",
            "host_shell",
            "python",
            "debug",
            "shell_with_login",
            "web_search",
            "web_fetch",
        } | {n for n in mcp_names if n.startswith(BROWSER_MCP_PREFIX)}

    def note(self) -> str:
        if self.hidden:
            return "Saved Network access is unavailable this turn. Explain the limit. Do not substitute the workstation."
        if not self.inventory:
            return ""
        text = (
            "Start with the saved Network. Use infra list for its inventory and infra show for an "
            "exact name. Ask which entry if unclear. The workstation and web cannot stand in for it."
        )
        if not self.diagnostic:
            return text
        text += (
            " This is a read-only question. Never propose a change or seek change access. "
            "infra check is reachability only. Report failures and unknowns."
        )
        if not self.targets:
            return text + (
                " Confirm the saved name and available Host access. If no diagnostic host is "
                "linked, explain what is missing and where the owner can check Settings → Host access."
            )
        return text + (
            ' Use host with action "diagnose", host set to the named machine and verb "'
            + self.diagnostic
            + '" without an argument. Use host verbs if uncertain.'
        )

    def refusal(self, tool: str, content) -> str:
        """A narrower scope for a direct status question, never a grant."""
        if not self.diagnostic or tool not in ("host", "infra"):
            return ""
        from src.agent_tools import hosts_tools, infra_tools

        if tool == "infra":
            args, problem = infra_tools.parse_args(content)
            if not problem and args["action"] in ("list", "show", "history", "zones"):
                return ""
            if (
                not problem
                and self.diagnostic == "health"
                and args["action"] == "check"
                and args.get("name", "").casefold() in self.labels
            ):
                return ""
        else:
            args, problem = hosts_tools.parse_args(content)
            if not problem and args["action"] == "hosts":
                return ""
            if not problem and args["action"] in ("verbs", "diagnose"):
                host = args.get("host", "").casefold()
                if (
                    # A hidden map cannot supply any names. A permitted
                    # direct host read still goes through Host access.
                    (host in self.targets or self.hidden and host)
                    and host not in hosts_tools.ALL
                    and not args.get("many")
                    and (
                        args["action"] == "verbs"
                        or self.diagnostic == "health"
                        or args.get("verb") == self.diagnostic
                    )
                ):
                    return ""
        return "Read-only request. " + self.note()


def refresh(
    words: str,
    *,
    named: tuple[tuple[str, str | None], ...] = (),
    hosts: tuple[str, ...] = (),
    can_diagnose: bool = False,
    can_read: bool = True,
) -> NetworkTurn:
    """Pass only (map label, linked host) pairs and direct host names mentioned
    by this person. An absent or ambiguous match never selects a default host."""
    if _WEB.search(words) or re.search(r"\bsearch\s+for\b", words, re.I):
        return NetworkTurn()
    # An explicit source wins. Otherwise reaching a saved entry is a check
    # of that entry, not a request to inspect the workstation's interfaces.
    reaching = _REACH.search(words)
    if _STATION.search(words) or reaching and not (_MAP.search(words) or can_read and named):
        return NetworkTurn(
            workstation=bool(
                re.search(r"\b(?:workstation|network tool)\b", words, re.I)
                and re.search(r"\b(?:interfaces?|reach|connectivity|network)\b", words, re.I)
            )
        )
    direct = _DIRECT.search(words) and not (_PUBLIC_NAME.search(words) or _FLEET.search(words))
    if not (_MAP.search(words) or direct or can_read and (named or hosts)):
        return NetworkTurn()
    # An action word inside a saved name ("Patch Bay 2") is data.
    intent = words
    if can_read:
        for label in (*[n for n, _ in named], *hosts):
            if label:
                intent = re.sub(r"(?<!\w)" + re.escape(label) + r"(?!\w)", "device", intent, flags=re.I)
    diagnostic = ""
    if not _CHANGES.search(intent) and not _FLEET.search(intent):
        diagnostic = "uptime" if _UPTIME.search(intent) else "health" if _STATUS.search(intent) or _REACH.search(intent) else ""
    if not can_read:
        return NetworkTurn(restricted=True, hidden=True, diagnostic=diagnostic)
    targets = set()
    if can_diagnose:
        if len(named) == 1:
            label, link = named[0]
            if link:
                targets.add(link.casefold())
                if not any(
                    h.casefold() == label.casefold() and h.casefold() != link.casefold() for h in hosts
                ):
                    targets.add(label.casefold())
        elif not named and len(hosts) == 1:
            targets.add(hosts[0].casefold())
    explicit = re.search(r"\b(?:shell|terminal|bash|browser|desktop|python)\b", words, re.I)
    return NetworkTurn(
        inventory=True,
        diagnostic=diagnostic,
        targets=frozenset(targets),
        restricted=bool(diagnostic or not explicit),
        labels=frozenset(n.casefold() for n, _ in named),
    )
