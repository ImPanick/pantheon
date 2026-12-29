# SPDX-License-Identifier: AGPL-3.0-or-later
"""The agent's HTTP surface. Read it in one sitting; that is the security model.

`P17-01`. Four routes, all authenticated, none of which changes anything —
`P17-05` decided that configuration is a separate risk class and does not ride
in on observation.

**Why `http.server` and not FastAPI.** Package rule 1: this runs on the
operator's host, and a host is not a place to install a web framework so a laptop
can describe its own interfaces. The stdlib server is enough for four read-only
routes on a LAN, and it is small enough that the reader can see there is no
fifth route hiding in it.

**Binding to loopback is the default and it is not the whole answer.** On Docker
Desktop the container reaches the host through `host.docker.internal`, which does
not arrive on `127.0.0.1`. So the bind address is a parameter with a loopback
default: the safe value ships, and the operator who needs the container to reach
it makes that choice deliberately and knows they made it. `Law 16` — nothing
listens beyond this machine unless a person said so.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Dict, Optional
from urllib.parse import parse_qs, urlsplit

if __package__ in (None, ""):  # running the file directly on the host
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from netagent import diag as host_diag
from netagent import discovery
from netagent import execute as host_exec
from netagent import guard
from netagent import neighbours as neighbour_table
from netagent import observe
from netagent.allowlist import ENV_CIDRS, ENV_HOSTS, Allowlist
from netagent.tokens import bearer_credential, load_or_create, token_matches

logger = logging.getLogger("netagent")

DEFAULT_PORT = 7010
DEFAULT_BIND = "127.0.0.1"

# The name this build answers to, so a caller can tell it reached the agent and
# not something else that happens to be on the port.
AGENT = "pantheon-netagent"
VERSION = 1


# Routes that need no target. Every one is a read; there is deliberately no
# writer (`P17-05`).
def _routes(allowlist: Allowlist,
            discovery_policy: "discovery.DiscoveryPolicy | None" = None,
            diag_enabled: bool = False,
            ) -> Dict[str, Callable[[], object]]:
    policy = discovery_policy if discovery_policy is not None else discovery.DiscoveryPolicy()
    return {
        "/health": lambda: {
            "agent": AGENT, "version": VERSION, "ok": True,
            # What this agent will answer for, so an operator can see the
            # boundary without guessing at it. Readable, never writable — there
            # is no route that sets it, which is the point of `P17-02`.
            "allowlist": allowlist.as_dict(),
            # `B2660`. Whether `/diag` answers, so Pantheon can say "turn it
            # on" rather than "it failed".
            "diag": bool(diag_enabled),
        },
        "/whoami": observe.whoami,
        "/networks": lambda: {"networks": observe.networks_seen()},
        # `P17-03`, and the owner's original ask. Not a scan: nothing is probed
        # and a quiet device does not appear. The table is the machine's; what
        # may be *reported* from it is the allowlist's, so the rows are filtered
        # here rather than inside the reader — one gate, at the door.
        "/neighbours": lambda: _neighbours_for(allowlist),
        # `P17-10`. The one route in this agent that SENDS. It takes no target —
        # the multicast groups are constants in `discovery.py` and every send
        # goes through `_assert_local_group` — so it is deliberately not in
        # `TARGET_ROUTES`: there is no `?target=` for it to read and therefore
        # nothing an injection can aim. The allowlist still applies, to the
        # *answers* rather than to a destination, because a broadcast cannot be
        # gated the way a target can and pretending otherwise would be the lie.
        # Off by default; `_discover_for` returns the refusal when it is off and
        # the handler turns that into a 403.
        "/discover": lambda: _discover_for(allowlist, policy),
        # `P17-11`. The boundary, readable. An operator should be able to see
        # what this agent will refuse without running something to find out, and
        # a list nobody can read is a list nobody can check.
        "/guard": lambda: {"rules": guard.rules(), "count": len(guard.rules())},
    }


def _neighbours_for(allowlist: Allowlist) -> Dict[str, object]:
    result = neighbour_table.neighbours()
    rows = result.get("neighbours") or []
    kept = neighbour_table.filter_to(rows, allowlist.allows)
    result["neighbours"] = kept
    result["count"] = len(kept)
    # Said out loud, because a filtered list that looks complete is worse than a
    # short one: an operator who allowed the wrong CIDR would otherwise conclude
    # their network is empty rather than that their allowlist is wrong.
    result["seen_total"] = len(rows)
    result["devices"] = sum(1 for r in kept if r.get("kind") == "device")
    result["withheld"] = len(rows) - len(kept)
    result["allowlist"] = allowlist.as_dict()
    return result


def _discover_for(allowlist: Allowlist,
                  policy: "discovery.DiscoveryPolicy") -> Dict[str, object]:
    """`P17-10`. The allowlist filters the answers; the policy decides whether
    the question is asked at all."""
    result = discovery.discover(policy, allowlist.allows)
    result["allowlist"] = allowlist.as_dict()
    return result


# Routes that take a `target`, and therefore go through the allowlist. Kept in
# their own table so that adding one cannot accidentally skip the gate: the
# dispatcher checks membership in THIS dict to decide whether a target is
# required, so a target route that forgot to check is not a shape this file has.
# `B2660`. The diagnose tier (`diag.py`): a named question and at most one
# argument, both held to a table compiled in here, so the route takes no
# command and no address. Off unless the operator starts the agent with
# `--allow-diag`; off, it answers 403 with the sentence saying how.
DIAG_ROUTE = "/diag"
DIAG_OFF = ("diagnose questions are off on this agent; start it with --allow-diag "
            "(or PANTHEON_NETAGENT_DIAG=1) to answer them")

TARGET_ROUTES: Dict[str, Callable[[str], object]] = {
    "/reach": observe.reach,
    # A forward lookup is an outbound channel — resolving
    # `<secret>.attacker.example.com` puts the secret in somebody's DNS logs
    # without a packet reaching the "target" — so names go through the same gate
    # as addresses, which means a forward lookup works only for a name the
    # operator listed with `--allow-host`.
    "/dns": observe.resolve,
}


class Handler(BaseHTTPRequestHandler):
    server_version = f"{AGENT}/{VERSION}"
    sys_version = ""          # do not advertise the Python version
    token_hash = ""           # set by `serve()`
    allowlist: Allowlist = Allowlist()
    exec_policy: host_exec.ExecPolicy = host_exec.ExecPolicy()
    # `P17-10`. Off unless `serve()` was told otherwise, and the class default
    # being the safe one is what makes a forgotten wiring fail closed.
    discovery_policy: discovery.DiscoveryPolicy = discovery.DiscoveryPolicy()
    # `B2660`. Off unless `serve()` was told otherwise, for the same reason.
    diag_enabled: bool = False

    def log_message(self, fmt, *args):  # noqa: A003
        # The default writes to stderr with no level and no logger. Route it so
        # an operator can silence it, and never log the Authorization header —
        # `BaseHTTPRequestHandler` does not, but the next person adding a log
        # line here should see the rule stated.
        logger.info("%s - %s", self.address_string(), fmt % args)

    def _send(self, code: int, payload: object) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        # Nothing here is for a browser, and a browser reaching it should not be
        # able to keep the answer or be talked into sending one.
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _authorised(self) -> bool:
        raw = bearer_credential(self.headers.get("Authorization", ""))
        return bool(raw) and token_matches(raw, self.token_hash)

    def _target(self) -> Optional[str]:
        query = parse_qs(urlsplit(self.path).query)
        values = query.get("target") or []
        return values[0].strip() if values and values[0].strip() else None

    def do_GET(self) -> None:  # noqa: N802  (stdlib naming)
        path = urlsplit(self.path).path.rstrip("/") or "/health"
        if not self._authorised():
            # 401 before the route lookup, so an unauthenticated caller cannot
            # learn which paths exist by comparing 401 against 404.
            self._send(401, {"error": "unauthorized"})
            return

        plain = _routes(self.allowlist, self.discovery_policy, self.diag_enabled)
        if path == DIAG_ROUTE:
            self._diag()
            return
        if path in TARGET_ROUTES:
            target = self._target()
            if not target:
                self._send(400, {"error": f"{path} needs a ?target="})
                return
            # `P17-02`. The gate, and it is the only door: the dispatcher decides
            # a route needs a target by its membership in `TARGET_ROUTES`, so a
            # new target route cannot be added without arriving here. Refused
            # because the address was never named — not because anything
            # declined, which is not a security control.
            if not self.allowlist.allows(target):
                self._send(403, {"error": self.allowlist.refusal(target),
                                 "allowlist": self.allowlist.as_dict()})
                return
            try:
                self._send(200, TARGET_ROUTES[path](target))
            except Exception as e:  # noqa: BLE001
                logger.exception("route %s failed", path)
                self._send(500, {"error": f"{type(e).__name__}"})
            return

        handler = plain.get(path)
        if handler is None:
            self._send(404, {"error": "no such route",
                             "routes": sorted(list(plain) + list(TARGET_ROUTES) + [DIAG_ROUTE])})
            return
        try:
            payload = handler()
        except Exception as e:  # noqa: BLE001
            logger.exception("route %s failed", path)
            self._send(500, {"error": f"{type(e).__name__}"})
            return
        # `P17-10`. A route that is switched off answers 403 with its own
        # sentence, so a refusal reads the same way an allowlist refusal and an
        # exec refusal already do and a caller has one shape to handle. 200 with
        # an empty list would be indistinguishable from "your segment is quiet",
        # which is the wrong thing to tell an operator who has not turned it on.
        if isinstance(payload, dict) and payload.get("enabled") is False:
            self._send(403, {"error": payload.get("detail", "this route is off"),
                             **payload})
            return
        self._send(200, payload)

    def _diag(self) -> None:
        """`B2660`. One named question, answered from `diag.VERBS`. No verb
        lists the questions; an unknown verb or a bad argument is a 400 with
        the table's own sentence. The answer is the host's, exit code and all."""
        if not self.diag_enabled:
            self._send(403, {"error": DIAG_OFF, "enabled": False})
            return
        query = parse_qs(urlsplit(self.path).query)
        verb = (query.get("verb") or [""])[0].strip()
        arg = (query.get("arg") or [""])[0].strip()
        if not verb:
            self._send(200, {"verbs": host_diag.verbs()})
            return
        result = host_diag.run(verb, arg)
        if not result.get("allowed"):
            self._send(400, result)
            return
        self._send(200, result)

    def _body(self) -> Dict:
        """The JSON body, bounded. An unbounded read on an authenticated-but-
        cheap path is still a way to make a small process hold a large string."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return {}
        if length <= 0 or length > 64 * 1024:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8")) or {}
        except (ValueError, UnicodeDecodeError):
            return {}

    def do_POST(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path.rstrip("/") or "/"
        if not self._authorised():
            self._send(401, {"error": "unauthorized"})
            return
        if path != "/exec":
            # `P17-05` still holds for everything else: changing firewall rules,
            # router settings or DHCP is a different risk class from reading
            # them, and the thing that describes your network still cannot break
            # it. `/exec` is the one writer, added by `D-2026-09-11-01` because
            # the owner asked for it and set the ceiling.
            self._send(405, {"error": "this agent has one writer, /exec; "
                                      "everything else is read-only (P17-05)"})
            return

        # `B2672`. The host's own off switch for changes: while
        # /etc/pantheon/hold exists, the one writer refuses, whoever asks.
        from netagent import change as host_change
        body = self._body()
        command = str(body.get("command") or "").strip()
        if host_change.held() and not host_change.only_asks(command):
            self._send(403, {"allowed": False, "error": host_change.HELD, "held": True})
            return

        def _execute(line: str, most: Optional[int] = None) -> Dict:
            return host_exec.run(
                line,
                policy=self.exec_policy,
                elevated=bool(body.get("elevated")),
                timeout=most or body.get("timeout"),
                cwd=(str(body.get("cwd")) if body.get("cwd") else None),
            )

        def _prepare(line: str) -> Dict:
            return host_exec.prepared(line, policy=self.exec_policy, elevated=bool(body.get("elevated")),
                                      cwd=str(body.get("cwd")) if body.get("cwd") else None)
        # `B2728`. A change with a timer, and the word to keep it: each command
        # in it runs as any other does here, by the same policy.
        result = (host_change.guarded(command, _execute, detach=False, prepare=_prepare) if command.startswith("@")
                  else _execute(command))
        if not result.get("allowed"):
            # 403 for a refusal, so it reads the same way an allowlist refusal
            # does and a caller has one shape to handle.
            self._send(403, result)
            return
        self._send(200, result)


def serve(*, bind: str = DEFAULT_BIND, port: int = DEFAULT_PORT,
          state_dir: Path | None = None, serve_forever: bool = True,
          allowlist: Allowlist | None = None,
          exec_policy: host_exec.ExecPolicy | None = None,
          discovery_policy: "discovery.DiscoveryPolicy | None" = None,
          diag_enabled: bool = False):
    allowlist = allowlist if allowlist is not None else Allowlist.from_env_and_args()
    exec_policy = exec_policy if exec_policy is not None else host_exec.ExecPolicy()
    discovery_policy = (discovery_policy if discovery_policy is not None
                        else discovery.DiscoveryPolicy())
    state = Path(state_dir) if state_dir else Path.home() / ".pantheon-netagent"
    token_hash, minted = load_or_create(state)
    if minted:
        # Once, on stdout, and never again — the file holds only the hash.
        print("\n" + "=" * 68)
        print("  A token was minted for this agent. Paste it into Pantheon:")
        print(f"\n      {minted}\n")
        print("  Settings -> Networks -> Agent. It is not recoverable from")
        print(f"  {state / 'token.json'}, which holds only its hash.")
        print("=" * 68 + "\n", flush=True)

    if exec_policy.enabled:
        # `B2728`. A change left waiting when this agent last stopped is put back.
        from netagent import change as host_change
        host_change.resume(lambda line: host_exec.run(line, policy=exec_policy))
    if allowlist.rejected:
        # Loud, because a typo in a security boundary that silently narrows it is
        # the kindest possible failure and still the wrong one.
        logger.warning("ignoring unparseable allowlist entries: %s",
                       ", ".join(allowlist.rejected))
    if allowlist.is_empty():
        logger.warning("no allowlist: this agent will refuse every target. "
                       "Start it with --allow <cidr> to answer for a network.")
    else:
        logger.info("allowlist: %s", allowlist.describe())

    if exec_policy.enabled:
        logger.warning("host execution is ENABLED. Commands from Pantheon will run "
                       "on this machine as %s.", os.environ.get("USERNAME")
                       or os.environ.get("USER") or "this user")
        if exec_policy.elevated_commands:
            logger.warning("these may request elevation: %s",
                           ", ".join(exec_policy.elevated_commands))
    else:
        logger.info("host execution is off (start with --allow-exec to enable it)")

    if discovery_policy.enabled:
        # Said at the same volume as host execution, because it is the other
        # thing this process does that the segment can notice. `P17-10`.
        logger.warning("discovery is ENABLED. This agent will send mDNS and SSDP "
                       "multicast on this segment when asked, waiting up to %.1fs "
                       "per query.", discovery_policy.wait)
    else:
        logger.info("discovery is off (start with --discover to enable it)")

    if diag_enabled:
        logger.warning("diagnose questions are ENABLED. Pantheon may ask the %d named "
                       "read-only questions in netagent/diag.py, as %s.", len(host_diag.VERBS),
                       os.environ.get("USERNAME") or os.environ.get("USER") or "this user")
    else:
        logger.info("diagnose questions are off (start with --allow-diag to enable them)")

    handler = type("BoundHandler", (Handler,),
                   {"token_hash": token_hash, "allowlist": allowlist,
                    "exec_policy": exec_policy,
                    "discovery_policy": discovery_policy,
                    "diag_enabled": bool(diag_enabled)})
    httpd = ThreadingHTTPServer((bind, port), handler)
    logger.info("netagent listening on %s:%s", bind, port)
    if not serve_forever:
        return httpd
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        # Ctrl-C is how an operator stops a foreground process. Letting the
        # traceback print would suggest something went wrong when the person
        # asked for exactly this; `finally` still closes the socket.
        pass
    finally:
        httpd.server_close()
    return httpd


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="netagent",
        description="The Pantheon network agent. Read-only; runs on the host.")
    ap.add_argument("--bind", default=os.environ.get("PANTHEON_NETAGENT_BIND", DEFAULT_BIND),
                    help="address to listen on (default 127.0.0.1; use the host's "
                         "LAN or bridge address if a container must reach it)")
    ap.add_argument("--port", type=int,
                    default=int(os.environ.get("PANTHEON_NETAGENT_PORT", DEFAULT_PORT)))
    ap.add_argument("--state-dir", default=os.environ.get("PANTHEON_NETAGENT_STATE", ""))
    ap.add_argument("--allow", action="append", default=[], metavar="CIDR",
                    help="a network this agent may be asked about, e.g. "
                         "192.168.1.0/24. Repeatable. With none given the agent "
                         f"refuses every target. Also read from ${ENV_CIDRS}.")
    ap.add_argument("--allow-host", action="append", default=[], metavar="NAME",
                    help="a single name this agent may be asked about. Names are "
                         "never resolved to decide membership, so a name matches "
                         f"only by exact listing. Also read from ${ENV_HOSTS}.")
    ap.add_argument("--allow-exec", action="store_true",
                    # env-spelling: `B91` holds this one. Widening would turn
                    # remote command execution on for a host carrying
                    # `PANTHEON_NETAGENT_ALLOW_EXEC=on`, which does nothing
                    # today. "Turning it on is a deliberate act" is this flag's
                    # own documented promise.
                    default=os.environ.get("PANTHEON_NETAGENT_ALLOW_EXEC", "").lower()
                    in ("1", "true", "yes"),
                    help="run commands sent by Pantheon on this machine. OFF by "
                         "default; turning it on is a deliberate act.")
    ap.add_argument("--allow-elevated", action="append", default=[], metavar="CMD",
                    help="a command that may request elevation, e.g. `net`. "
                         "Repeatable, empty by default. Elevation is the platform's "
                         "own (UAC / sudo), so a person still consents to it.")
    ap.add_argument("--exec-cwd", default=os.environ.get("PANTHEON_NETAGENT_EXEC_CWD", ""),
                    help="working directory for host commands (default: your home)")
    ap.add_argument("--discover", action="store_true",
                    # Same env-spelling discipline `--allow-exec` uses (`B91`):
                    # the strict list is the point, because a host carrying
                    # `PANTHEON_NETAGENT_DISCOVERY=on` should not start
                    # broadcasting because somebody guessed a truthy word.
                    # flag-spelling: the same three words `--allow-exec`
                    # takes, deliberately. This package imports nothing from the
                    # app (rule 1), so `src/env_flags.py` is unreachable from
                    # here — matching the neighbouring flag is the way to not be
                    # a fourth vocabulary rather than a fifth.
                    default=os.environ.get(discovery.ENV_DISCOVERY, "").lower()
                    in ("1", "true", "yes"),
                    help="answer /discover by sending mDNS and SSDP multicast on "
                         "this segment. OFF by default: everything else in this "
                         "agent only reads, and this one asks. Answers are still "
                         f"filtered to the allowlist. Also read from "
                         f"${discovery.ENV_DISCOVERY}.")
    ap.add_argument("--allow-diag", action="store_true",
                    # env-spelling: the strict list `--allow-exec` keeps (`B91`);
                    # this package imports nothing from the app, so
                    # `env_flags` is out of reach, and a fourth vocabulary
                    # would be worse than matching the neighbouring flag.
                    default=os.environ.get("PANTHEON_NETAGENT_DIAG", "").lower()
                    in ("1", "true", "yes"),
                    help="answer the named read-only questions in netagent/diag.py "
                         "(disk, memory, failed services, a service's journal, ...). "
                         "OFF by default. They take no command and no address.")
    ap.add_argument("--discover-wait", type=float, default=discovery.DEFAULT_WAIT_SECONDS,
                    metavar="SECONDS",
                    help=f"how long to listen per protocol (default "
                         f"{discovery.DEFAULT_WAIT_SECONDS}, capped at "
                         f"{discovery.MAX_WAIT_SECONDS})")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    serve(bind=args.bind, port=args.port,
          state_dir=Path(args.state_dir) if args.state_dir else None,
          allowlist=Allowlist.from_env_and_args(args.allow, args.allow_host),
          exec_policy=host_exec.ExecPolicy(
              enabled=args.allow_exec,
              elevated_commands=args.allow_elevated,
              cwd=args.exec_cwd or None),
          discovery_policy=discovery.DiscoveryPolicy(
              enabled=args.discover, wait=args.discover_wait),
          diag_enabled=args.allow_diag)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
