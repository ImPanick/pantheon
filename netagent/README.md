<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# The network agent

Pantheon runs in a container, and how much of your LAN a container reaches is
Docker's answer, not Pantheon's. When this agent was written the answer on the
owner's Docker Desktop was *nothing* — `192.168.1.1:80` timed out from inside
the container (measured 2026-09-11, `P17-01`). **It is no longer that answer**:
measured 2026-10-01 on Docker Desktop 29.7.2 for Windows, a container on the
default bridge and one on a compose network both reached the router
(`192.168.1.1:80` and `:443`) and the host's own `:445` (`B975`). So do not count
on Pantheon's container being cut off from your network; `THREAT_MODEL.md`
(Known Gap 1) says what that means for the agent's shell.

What a container still cannot do from inside Docker is see the network the way
the host does. Its neighbour table is the bridge's (`172.18.0.x`) and never your
devices, its addresses are the bridge's and never the host's — topology, not
permission, and on Docker Desktop no flag changes it. So that capability lives
here: a small read-only process you run on the machine that has the network, and
Pantheon holds a *credential* for it rather than the reach itself.

## What it is

Three modules, standard library only. No dependencies, nothing to install, and
nothing from the Pantheon application is imported — a test enforces both. It is
meant to be read in one sitting; that is the security model, not a style
preference.

| Route | Answers |
|---|---|
| `GET /health` | that it is running, and that it is this agent |
| `GET /whoami` | the hostname, and every address this host answers on, classified |
| `GET /networks` | the private `/24`s it sits on, ready to paste into Settings → Networks |
| `GET /neighbours` | the ARP/neighbour table — devices this machine has actually talked to |
| `GET /discover` | devices that answer mDNS/SSDP on this segment — **off unless you turn it on** |
| `GET /reach?target=…` | whether something is there, and which ports answered |
| `GET /dns?target=…` | reverse lookup of an address, forward lookup of an allowed name |
| `GET /diag?verb=…&arg=…` | one named read-only question about this machine (`diag.py`) — **off unless you turn it on** |

`/neighbours` is **not a scan.** It reads the machine's own cache — devices it
has exchanged traffic with recently. Nothing is probed and no packet is sent, so
a quiet device will not appear. That is deliberate: turning "look at my network"
into a sweep is how a convenience becomes something your IDS reports. Its rows
are filtered to the allowlist, and the answer says how many were withheld, so a
short list reads as a narrow allowlist rather than an empty network.

`/discover` **is the one route that sends**, and it is off until you start the
agent with `--discover`. Everything else here reads a file, a kernel table or a
socket's own source address; this one puts an mDNS query and an SSDP `M-SEARCH`
onto the segment, and the whole segment hears it. A self-hosted workspace that
starts broadcasting because it was installed is a surprise, and on a managed
network it is a surprise somebody's IDS writes down — so it is a switch you
throw, not a default (`P17-10`, `D-2026-09-18-03`). Switched off, the route
answers **403** with a sentence saying how to turn it on, rather than `200` with
an empty list: "your segment is quiet" and "you never enabled this" are different
answers and must not look alike.

Three things about it that do not move:

* **It takes no target.** The two multicast groups are constants in
  `discovery.py` and every send is checked against them, so there is no
  parameter — on either side of the wire — through which an address can arrive.
  *"Discover 169.254.169.254"* has nowhere to be put.
* **Its packets cannot leave this segment.** Every socket sets
  `IP_MULTICAST_TTL = 1`; a router decrements it to zero.
* **SSDP's `LOCATION:` header is reported and never fetched.** Following it would
  be an HTTP request, from the process that has your LAN, to an address chosen by
  whatever answered. The header is data; the fetch would be the hole.

Answers are filtered to the allowlist and the count of what was withheld is
reported beside them — a broadcast cannot be gated the way a target can, so the
honest shape is to gate the answers and say so. **DHCP leases are deliberately
not here:** they belong to your router, reading them means credentials for a
per-vendor undocumented API, and that is an integration rather than an
observation. What the router volunteers over SSDP is on the segment and is
reported; we do not log in to anything.

`/dns` is gated like `/reach` and for a reason worth stating: a **forward** lookup
is an outbound channel. Resolving `<secret>.attacker.example.com` puts the secret
in somebody's DNS logs without a single packet reaching the "target". So a forward
lookup works only for a name you listed with `--allow-host`; reverse lookups of
allowed addresses are unaffected and are the common case.

Every route needs the token. `POST` returns **405** — changing firewall rules,
router settings or DHCP is a different risk class from reading them, and bundling
it in would mean the thing that describes your network can also break it
(`P17-05`).

## Diagnose questions

`GET /diag` answers the questions in `diag.py` and nothing else: disk, inodes,
memory, processes, failed services, one service's status or journal, errors
since a time back, kernel warnings, listening ports, interfaces, routes, the
OS, the clock, Docker containers and one container's logs or state, ZFS, a
disk's SMART health, a Proxmox cluster. With no `verb` it lists them.

Each is a fixed program and fixed flags, run without a shell, with at most one
argument held to a pattern (a service name, a container name, a disk under
`/dev`, a time back like `6h`). There is no parameter for a command or an
address, so a read-only question cannot be turned into a write by how it is
phrased. It is **off until you start the agent with `--allow-diag`**
(`PANTHEON_NETAGENT_DIAG=1`); off, it answers 403 with the sentence saying so.

The questions run as whoever started the agent. A question that needs more —
another user's journal, a disk's SMART data, the Docker socket — answers the
host's own refusal, which is the honest answer; give that account read access
(the `systemd-journal` or `adm` group, say) rather than running the agent as
root. The `docker` group is root on that machine, so think before adding it.

The same table is the forced command an SSH certificate's diagnose principal
runs: `python3 -m netagent.diag` reads the question from
`SSH_ORIGINAL_COMMAND`.

## The runner

`python3 -m netagent.runner` answers the same table without listening on
anything: it dials Pantheon (`PANTHEON_RUNNER_PORT` on the Pantheon side)
and waits for questions, for a host behind NAT or one whose owner will not
open a port. Pantheon issues its key and certificate; in Settings → Host
access, add the host as *Runner*, press **Enroll**, and on the host:

```
python3 -m netagent.runner --enroll pantheon-runner.txt   # once; then delete the file
python3 -m netagent.runner                                # keep it running
python3 -m netagent.runner --hold                         # connected, refusing every question
python3 -m netagent.runner --allow-change                 # also run fixes a person approved
# as a systemd service, write KillMode=process: a job of a plan then outlives a restart of the runner
```

With `--allow-change` it also runs the fixes a person approved in Pantheon,
through the change gate (`netagent/change.py`): nothing while
`/etc/pantheon/hold` exists, the compiled guard first, then the one command.
Without it, it only answers diagnose questions.

It keeps the key in `~/.pantheon-runner` (`--state-dir`), readable by its
own account only. The connection is mutual TLS 1.3 with ML-DSA-65
certificates and the X25519MLKEM768 key exchange; Python 3.14 cannot choose
the group, so the runner starts itself again with an OpenSSL configuration
that allows only that one. It needs OpenSSL 3.5 or later and says so on
anything older. Enrolling the host again, or removing it, cuts the runner
off within seconds.

## The allowlist

**This is the boundary, and it is set here rather than in Pantheon.** `P17-02`:
a gate the gated party can widen is not a gate, and Pantheon is the gated party.
A Pantheon that has been talked into anything at all — by a web page, by a
document, by anything it was asked to read — still cannot widen this, because
the widening move does not exist on its side of the wire.

```
python -m netagent.server --allow 192.168.1.0/24
```

Add `--discover` if you want `/discover` to answer; it is off otherwise, and
`--discover-wait SECONDS` sets how long it listens per protocol (default 2.5,
capped at 6).

Repeatable. `--allow-host nas.local` names a single host. Also read from
`PANTHEON_NETAGENT_ALLOW` and `PANTHEON_NETAGENT_ALLOW_HOSTS`; the command line
wins.

**With nothing allowed the agent refuses every target.** Not "allow all until
configured" — the point is that `10.0.0.0/8` is refused *because it was never
named*, and a list that starts open has no such answer to give. `/whoami` and
`/networks` still work, because they describe this machine rather than reach
anything; run them first to see what you have, then allow what you meant.

Names are never resolved to decide membership. `--allow 127.0.0.0/8` does **not**
allow `localhost`, deliberately: resolving would make the boundary depend on DNS
answered by whichever network you happen to be on, which is the ambiguity an
allowlist exists to remove. List the name if you want the name.

An unparseable CIDR is **reported**, not silently dropped — a typo in a security
boundary that quietly narrows it is the kindest possible failure and still the
wrong one.

## Running it

```
python -m netagent.server --allow 192.168.1.0/24
```

On first run it mints a token and prints it **once**:

```
====================================================================
  A token was minted for this agent. Paste it into Pantheon:

      pan_…

  Settings -> Networks -> Agent. It is not recoverable from
  ~/.pantheon-netagent/token.json, which holds only its hash.
====================================================================
```

Paste it into **Settings → Networks → Network agent**, along with the address.
Press *Check connection*.

### The bind address

It listens on `127.0.0.1:7010` by default. **Nothing listens beyond this machine
unless you say so** — that is `Law 16`, and it means the safe value is the one
that ships.

If Pantheon runs in Docker on this same machine, the container reaches the host
through `host.docker.internal`, which does **not** arrive on loopback. Bind to
the address the container can see and set the address in Pantheon to match:

```
python -m netagent.server --bind 0.0.0.0 --port 7010
```

…and in Pantheon: `http://host.docker.internal:7010`.

Binding to `0.0.0.0` puts the agent on your LAN. It is authenticated, read-only
and refuses an unknown token — but it is a listener, and you should know you
opened it. If your firewall can scope the port to the Docker bridge only, do
that.

### Keeping it running

Deliberately **not** a service installer. A background service is the kind of
change that is easy to install and hard to remember you installed, and this
process has the LAN. Start with a terminal you can see. When you want it to
survive a logout, use your platform's own scheduler, where it shows up in a list
you already know how to read:

**Windows** — Task Scheduler, *Create Task*:
- *Triggers*: At log on
- *Actions*: Start a program — `pythonw.exe`, arguments
  `-m netagent.server --bind 0.0.0.0 --allow 192.168.1.0/24`
- *Start in*: your Pantheon checkout

**macOS / Linux** — a user-level `launchd` job or `systemd --user` unit in the
usual place. Nothing here needs root, and if something tells you it does, that is
worth stopping to read.

## Environment

| Variable | Default | Meaning |
|---|---|---|
| `PANTHEON_NETAGENT_BIND` | `127.0.0.1` | address to listen on |
| `PANTHEON_NETAGENT_PORT` | `7010` | port |
| `PANTHEON_NETAGENT_STATE` | `~/.pantheon-netagent` | where the token hash is kept |
| `PANTHEON_NETAGENT_ALLOW` | *(empty — refuses everything)* | networks it may be asked about |
| `PANTHEON_NETAGENT_ALLOW_HOSTS` | *(empty)* | single names it may be asked about |
| `PANTHEON_NETAGENT_DISCOVERY` | *(empty — off)* | `1`, `true` or `yes` answers `/discover`; same three words `--allow-exec` takes |

## If the token is lost

Delete `token.json` in the state directory and restart. A new one is minted and
printed. The old one stops working immediately, which is the point of storing
only a hash: the file is not the credential, so losing the file is a
re-pairing rather than a leak.

## Vendor names

`netagent/oui.py` answers *"who made this?"* from a table that **ships with us** —
there is no lookup service, no API key, and no runtime fetch. A test asserts the
module imports nothing that can open a socket, which is a stronger statement than
*"we do not call one"*.

The shipped seed is deliberately tiny, and every answer says where it came from:
`seed`, `imported`, or `unknown`. **A table that is wrong about a device you own
is worse than one that says "I don't know"** — a wrong vendor gets acted on and an
absent one gets looked up. So `unknown` is a normal answer and reads as one.

A locally administered address — a randomised phone MAC, a VM, a container — says
so explicitly rather than reporting an unknown vendor, because there is no
manufacturer to find and you should stop looking.

To widen it, download `oui.csv` from IEEE yourself and import it:

```python
from pathlib import Path
from netagent.oui import import_table
import_table(Path("oui.csv"), Path("data/oui.json"))
```

Answers then come back as `imported`. The organisation address IEEE publishes is
dropped on the way in: a postal address is not a thing this product should be
storing about anybody.
