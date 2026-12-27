# Threat Model

Pantheon is a **self-hosted AI workspace with privileged local access**. This document states the trust boundary so contributors can reason about security decisions without reading through the full auth and middleware stack.

## Trust Boundary

Pantheon is designed for **trusted users on a private network**, not public exposure. The README describes it as "treat it like an admin console" — that framing is accurate. A logged-in admin can execute shell commands, read and write files, send email, and control model serving. This is intentional. The threat model does not try to prevent admins from doing these things. It does try to prevent:

- Unauthenticated access
- Non-admins reaching admin-only capabilities
- The AI agent acting on instructions injected through untrusted content (web results, emails, fetched pages, memories)
- Internal services (ChromaDB, Ollama, SearXNG, etc.) being reachable from outside the host

## Roles and Capabilities

| Capability | Admin | Non-admin (default) |
|---|---|---|
| Chat with agent | ✓ | ✓ |
| Browser tool | ✓ | ✓ |
| Documents | ✓ | ✓ |
| Research mode | ✓ | ✓ |
| Image generation | ✓ | ✓ |
| Memory management | ✓ | ✓ |
| Shell / Python execution | ✓ | ✗ |
| File read / write | ✓ | ✗ |
| Email send / read | ✓ | ✗ |
| MCP tools | ✓ | ✗ |
| Calendar management | ✓ | ✗ |
| Token / webhook management | ✓ | ✗ |
| Model serving | ✓ | ✗ |
| Vault | ✓ | ✗ |
| Settings | ✓ | ✗ |

Non-admin defaults are in `core/auth.py:DEFAULT_PRIVILEGES`.

**Tool enforcement is two gates, and the order matters.** `src/tool_execution.py:_ADMIN_ONLY_TOOLS` (11 names) is checked **first**, with its own refusal message; `src/tool_security.py:NON_ADMIN_BLOCKED_TOOLS` is checked after it. All 11 names in the first gate are currently also in the second, so a name removed from one of them is still refused by the other — which means **a prune of either list looks harmless in a manual test and may not be** (`P2-25` found exactly that). Treat the two as a pair: change one, re-read the other. Any tool whose name starts with `mcp__` is also blocked for non-admins.

Admins get full access to every **declared** privilege regardless of stored values. An undeclared key — a typo, or a name from a newer build — resolves to denied for everybody, admins included, because a privilege the registry has never heard of cannot be granted on the strength of a name (`P11-01`).

## Authentication

- **Sessions:** bcrypt passwords, session tokens that last seven days at most. `data/sessions.json` holds only the SHA-256 of each token (`B2452`), written atomically via `core/atomic_io.py`, so a copy of the file signs nobody in. A file from before that is converted when it is read, and nobody is signed out.
- **Idle sign-out** (`B2740`): a session nobody has touched for the admin's limit ends (a day until one is set, 0 for never; Settings → Users → Registration). Only the page's report of a real press, click, tap, scroll or pointer move counts (`static/js/idleSignOut.js`, `POST /api/auth/activity`); a poll or an open stream does not. The server enforces it, so a page that never reports only ends sooner. A script running in the person's own page could report for them, which gains it nothing the cookie does not already give.
- **2FA:** TOTP with 8 single-use backup codes. Verified after password check, before session issuance. The secret, a pending one and the backup codes are sealed with the data key (`B2452`), opened only to be checked, and fail closed: with the key gone, `/api/ready` says so and those people cannot sign in until it is back or `scripts/reset_password.py --disable-2fa` is run. A code works once, checked and marked in one step across every copy of Pantheon on the data directory. Copies set aside by a migration before this (`data/retired`) still hold the old plain values: purge them under Admin → Left behind.
- **What sealing with the data key covers:** a copy of the JSON or the database without `data/.app_key`. Someone who has the whole data directory has the key too; that is what the sealed backup (`B2451`) and disk encryption are for.
- **Backups** (`scripts/pantheon-backup`, `B2451`): sealed by default under a passphrase, AES-256-GCM in chunks bound to their order, their file and its end, so a changed, cut or spliced backup is refused before anything is restored. An attacker with the file can guess passphrases offline at the cost of one scrypt (128 MB) a guess, so its strength is the passphrase's. `--plain`, and every backup made before this, is not sealed.
- **API tokens end** (`B2741`): a new one lasts 90 days unless its maker says otherwise, a paired phone's a year; checked against the clock on every request. Tokens from before have no end date until someone gives them one, and the self check names what ends within two weeks.
- **Reserved usernames:** request sentinels and the Default/Local storage owner cannot be registered or renamed into. `core/auth.py:84` exposes them as `RESERVED_USERNAMES`, but the list itself lives in `src/owner_identity.py:RESERVED_AUTH_USERNAMES` — add a reserved name there, not in `core/auth.py`, or only one of the two will know about it.
  - `internal-tool` is security-critical: `core/middleware.py:require_admin` treats any request where `request.state.current_user == "internal-tool"` as the in-process tool loopback and, when it names no person, as Pantheon itself — admin. A real account with that name would silently pass every `require_admin` check.
- **Orphan sessions:** `validate_token` re-checks that the user record still exists on every call. A deleted user's cookie is dropped on next request rather than continuing to authenticate.
- **There is always authentication** (`D-2026-10-07-02` §2, the owner: *"there is always authentication. What's toggleable is registration. We keep it this way."*). `AuthMiddleware` (`app.py`) is installed unconditionally; nothing reaches the app or its API without a session, a bearer token, the agent's loopback token, or a route in `AUTH_EXEMPT_EXACT` / `AUTH_EXEMPT_PREFIXES` / `AUTH_EXEMPT_PATTERNS` (the sign-in page and its assets, first-run setup, the sign-up route, three public reads under `/api/auth/` — reads only, since an exemption names its methods and the writes on those paths are an admin's (`B542`) — `/api/health`, `/api/version`, `/api/ready` with nothing but its verdict for a caller with no session (`B441`), and the task webhook whose URL carries its token). Until 0.2.0 three variables opened that door: `AUTH_ENABLED=false` (no middleware at all, and 20 `auth_disabled()` branches in 17 files — `require_user` and `require_admin` among them — answered nobody as the owner; measured on `fcd559e`, comments and the one-line `_auth_disabled` wrapper not counted), `LOCALHOST_BYPASS=true` (a direct loopback request with nobody on it), and `PANTHEON_SINGLE_USER` (an anonymous calendar request filed under a shared owner). Each is ignored now, and named once in the log at start (`src/owner_identity.warn_ignored_auth_switches`) — ignored rather than refused, so an instance that carried one comes up behind its sign-in page, which asks for the admin account when none exists. `tests/test_there_is_always_authentication.py` boots the real app with each set.
- **Registration is the switch.** Whether people may make their own accounts is `signup_enabled` in `auth.json`, off unless an admin turns it on (Settings → Users → *People can sign themselves up*, `PUT /api/auth/open-signup`). Off, the sign-in page offers no sign-up and `POST /api/auth/signup` refuses with a sentence; an admin creates accounts either way (`POST /api/auth/users`).
- **The first account is the admin, and the first caller makes it.** Until an account exists the sign-in page offers first-run setup to whoever reaches it, and every gate answers "not an admin" in the meantime (`owner_is_admin_or_single_user`, `owner_has_admin_task_privileges`). Keep a fresh instance on loopback until its admin exists; a Docker container's first boot makes `admin` itself only when `PANTHEON_ADMIN_PASSWORD` names its password (`setup.py`); otherwise the first visit's setup makes it.

## Internal Tool Loopback

Agent tool calls reach admin-gated HTTP routes over an in-process HTTP loopback. The mechanism:

1. At app startup, `core/middleware.py:21` sets `INTERNAL_TOOL_TOKEN` to `os.environ.get("PANTHEON_INTERNAL_TOKEN") or secrets.token_hex(32)`. Left unset — which is the default and the intended state — it is a fresh random value per process, never persisted and never sent to clients. **`PANTHEON_INTERNAL_TOKEN` is an override, and setting it makes the token as durable and as secret as wherever you put it.** Anything holding that value can call every `require_admin` route on this instance without a session.
2. Loopback requests carry `X-Pantheon-Internal-Token: <token>` or have `request.state.current_user` already set to `"internal-tool"` by the auth middleware.
3. `require_admin` recognises either signal. A loopback that names no person is Pantheon itself (the scheduler, the Forge lifecycle loop) and passes. One that names a person — `X-Pantheon-Owner`, which the auth middleware attributes the request to — is asked what that person's own request is asked: are they an admin (`B1175`, 2026-10-03; until then the token passed whoever it named). An auth-off install passed everyone until 0.2.0; there is none now (`D-2026-10-07-02` §2).

The agent may be running in a non-admin user's session. Tool dispatch first calls `src/tool_security.py:owner_is_admin_or_single_user` and refuses the admin-only tools (`app_api` among them) to a non-admin owner, and since `B1175` the route's own gate holds under that: a loopback naming a non-admin is refused by `require_admin` wherever the person would be. **Every tool loopback names its person** (`B1179`, 2026-10-03): `src/tool_execution.py:execute_tool_block` binds the person a call acts for beside its workspace, and `src/tools/_common.py:_internal_headers` names them whenever its caller names nobody — before that, Forge's read tools named nobody, so a non-admin's assistant read the admin's Forge state and ran `ssh` to a host it named through `/api/shell/exec`. That route's own gate (`routes/shell_routes.py:_require_admin`) asks the same question of a named person the middleware found no account for. What still names nobody acts for nobody: the scheduler's `cookbook_serve` action (an admin-only task action) and the Forge lifecycle loop, each with headers of its own.

## The Workstation (`P20`, `D-2026-09-30-03`)

An admin can give the agents a separate Ubuntu machine — a container beside Pantheon, a VM, or any host running
`workstation/agentd.py` — and when it is on (and `workstation_route_tools` is on, the default) the agent's
`bash`, `python` and file tools run **there**, as a Unix account per person, instead of in Pantheon's own process.
Off by default; nothing calls it until an admin switches it on in Settings → Workstation.

**What it holds.** Each person's workstation home (their files, tools they installed into it, their shell
history) and, while an agent works, that person's display. **No Pantheon secret**: no model keys, no auth file,
no session store, no Pantheon volume except the pairing one and each person's projects folder
(`data/projects`, shared read-write so a project is one folder on both sides, `B1417`). A process inside the workstation that reads every
file it can reach learns nothing that drives Pantheon.

**What the token grants.** One bearer token, generated by the daemon into a volume only the two services mount
(or set as `PANTHEON_WORKSTATION_TOKEN` on both sides for a remote daemon). It lets its holder drive the
workstation — run commands as any per-person account, read and write their homes, see and drive their displays,
reset a home, and change the daemon's `sudo` — and **nothing in Pantheon**. Pantheon never sends it to a
browser, an admin's included (`WITHHELD_SETTING_KEYS`); the panel is told only whether there is one and where it
came from. The backup download (Settings → Data Backup) leaves it out too, and a restore never writes it, because
it pairs again on its own from the volume (`B958`, `D-2026-10-01-01`). **The backup does carry every other key saved
in settings — search-provider API keys, the GitHub and network-agent tokens — unencrypted**, because a restore
needs them; the panel says so beside the button. Treat the file as you would the settings file itself. The agent may read but never write any workstation setting (`_SELF_RESTRAINT_KEYS`), because a new
`workstation_url` would send the token, and every command, to whoever answers there. The address is an admin
setting, not content, so it is not put through the SSRF validators: every request path comes from
`workstation/protocol.ROUTES` and no parameter lets a model name where a request goes.

**Who may use it.** Admins, and anyone an admin grants `can_use_workstation` (per person in Settings → Users, or
by role). A bearer API token does not inherit its owner's workstation (`require_user`, `B70`).

**`sudo` (by backend unless an admin chose, `B1428`).** Unset, it is on in a person's own VM and off in the
shared container. With it on an agent can install software — and, in the container, because people are separated by
Unix accounts inside one machine, **can read other people's workstation homes**. The panel says so beside the
switch — and, on the VM backend, that each person's machine is separate (`B981`: the sentence follows the kind of
machine the daemon says it is). With it off each home is jailed by the daemon (`outside_home`). Turning it off applies from then on: it cannot take back what an agent already did as root inside the container. Recreating the container does, with every home and account kept (`B956`). The VM backend (`P20-07`) is the
stronger wall between people when that matters.

**The network (full by default) and its adversary (`Law 17`).** The owner chose full network — the internet and
the LAN. The adversary this accepts, named: content the agent reads (a web page, a README, a mail) steers it into
running code that reaches devices on the owner's network. What stands between that code and Pantheon is the
container boundary and the absence of any Pantheon secret inside it; what stands between it and the LAN is the
network mode, which an admin can narrow to *internet only* (no private, shared, link-local or metadata address) or
*none*. **With `sudo` on that code is root in the workstation, so the mode is held where root there cannot reach**
(`P20-06`): the overlay's `workstation-net` container owns the network namespace the workstation runs in and is the
only one holding `CAP_NET_ADMIN`; the workstation holds neither it nor `CAP_NET_RAW`, and Pantheon sets the mode
with a token from a volume the workstation does not mount. Measured 2026-10-01 in the image: as an account and as
root alike, *internet* reached a public host and was refused the LAN and `169.254.169.254`, *none* was refused
both; root's `nft flush ruleset`, raw and packet sockets and `unshare -n` were all refused. Two conditions are
load-bearing and the overlay states both: with `CAP_NET_RAW` kept, root wrote its own Ethernet frames past the
rules and reached a refused LAN host; with `CAP_NET_ADMIN` given to the workstation, root could rewrite the gate's
rules, and the daemon reports that and the panel then says *only while sudo is off*. Where there is no gate — a
VM, another machine — the daemon holds the mode for workstation accounts when it can (`meta skuid` rules), which an
agent with `sudo` lifts in one command; the panel says so. A workstation started without the gate holds nothing,
and the panel says that and how to recreate it. *Not covered*: a public address that leads back into the LAN (a
router's own WAN address, a relay the owner runs), and DNS — under *internet* names still resolve through the
resolver the container was given.

**No machine shares a network with the stores.** The workstation, the VMs and the phones are on a network of their own
(`machines` in the compose files, `pantheon-machines` on Swarm); only the app is on both. On Kubernetes a NetworkPolicy
lets only the app's pods open Chroma, and holds only where the cluster's network enforces policies. *Not covered*: a
store an admin runs elsewhere, at an address the machines can reach.

**The power switch, in an agent's hands (`B2762`, `D-2026-12-25-10`).** An agent turns its person's own VM on, off
and round with no card, and the person gets a notice each time. *The adversary* is a page or a mail the agent reads
that tells it to cut the power. What bounds it: the account is the one the run is for, and nothing in the call names
another; a machine several people share is never switched, only that person's desktop; it is refused while the person
holds the screen, while a command runs, and while another chat, goal, scheduled or background job of theirs works in the VM; open
windows are named before they are closed; six switches an hour, turning on what was turned off among them; a shutdown is a clean one and the disk is kept; and a
VM whose image starts fresh at every boot is not switched by an agent at all, since that would erase it. *Not covered*:
an unsaved document in a window the agent decided was done with. A person who wants a card for it sets *Ask* in their
tool rules, or a rung that asks every time, and both still apply. The feature switched off by an admin is not "off" in
this sense: an agent says so and never switches it on.

**A job on the watched screen (`B2760`).** Asked for in the VM, a job is typed on a display its person, an admin and
an invited pair can see. So the login tools that hand a command a vault secret (`shell_with_login`) are off for that job,
no tool types a vault value on the screen, and the agent is told to stop at a password and have the person take over.
Commands that delete or overwrite ask when they are typed on the screen as they do in a shell, and one typed in parts
over a turn is read whole. *Not covered*: a command put together another way (pasted, picked from the shell's history,
or written to a file and run), or in parts across two turns.

**The backend switch and the host's Docker (`B1478`).** Where the operator added `docker/host-docker.yml` — the
The Forge's opt-in, broad control of the host's Docker daemon — an admin's *Backend* choice also starts that backend's
containers and stops the other's, and the panel starts, stops, restarts and reads the logs of each. The code that
does it (`src/workstation_control.py`) acts only on containers labelled with Pantheon's own compose project and one of
the workstation's service names, only with those four calls, and never creates, pulls, builds or removes anything;
every route is `require_admin`. What it adds to the opt-in's existing risk is a second admin feature that uses the
socket, not a wider use of it: an attacker who can act as an admin already had the Forge's control of the host's
Docker. Without the opt-in the switch only chooses which daemon Pantheon talks to.

**Each person's networks (`B1475`).** A person's own declared networks are read only in their own runs and grant no
reach — they classify, scope and mark untrusted, as the install's do. A network may name a login in the person's own
vault; the admin's view of everyone's networks carries only that one is linked (`login_linked`), the item's id being
dropped in `person_networks.everyone` before any route, so no page or API answer an admin reads holds which login or
anything in it.

**Each person's infrastructure map (`B2720`–`B2723`).** One map per account (`src/infra.py`): names, addresses, ports,
what runs inside what, and at most the id of a vault item. Another person's entry is *not found*. An admin reads
everyone's names, addresses and ports (`infra.everyone`) and of a login only `login_linked`; notes stay the person's.
An entry **grants nothing**: a check (`src/infra_check.py`) goes only to the map's address, never one a model gives,
and is refused for an untrusted network, a host outside the run's scope, loopback, link-local (cloud metadata) and
multicast, before a connection and again on what a name resolved to; the page is then read at the address that was
checked, following no redirect elsewhere. What a service answers is outside content and is cut short and quoted.

The risk it adds is a false entry: a page or a file that says "the backup server is 10.0.0.66", believed by a model.
A model's write is therefore held to the person's own sealed messages in that chat (`src/infra_words.py`); anything
else is a suggestion only they can add, a detail they did not say is left off, `remove` always asks, and every change
is undoable and names its door. **No tool, chat or learned change can link a login**: only a signed-in person's own
request does (`request_is_a_person`), and a password typed there goes to the vault and is in no answer, change row or
log. The person's sentence is not kept beside a change, because people type passwords beside addresses. What is left:
a person who pastes a stranger's text as their own message has said it, and the card's Undo is what answers that.

**Changes from that map (`B2727`, `B2728`, `D-2026-12-25-07`).** With `infra change` Apollo proposes a whole plan: steps
on several things in order, how each is undone, and what proves it worked. A step is a command through that host's own
change gate (its hold file, guard, change account and root list, as under Host Access) or one web request to the thing's
address on the map. The adversary is the same as there, whoever wrote what the model read, and what they can reach is a
**card**: every step, address, login name, way back and warning is on it, it asks in every mode (Auto, earned trust and
an earlier yes do not cover it), and a labeled chat has no such tool. The yes is for exactly that text and for what its
names stood for when the card was made: when a thing, its address, the machine under it or its login is another by the
time the plan runs or is put back, nothing runs. A letter that can't be seen on a card is refused.

- *Before the first step* every host, right, network, login and root line the plan needs is checked, so a plan that would
  stop halfway for one of those reasons changes nothing.
- *A login* is read from the vault as a request is made and given on standard input to the one process that sends it: the
  system's own Python, isolated from the folder it starts in, so a file a model wrote is not loaded beside it. It is not in
  the model's call, the card, the plan that is kept, a command line, an environment or a log, and every spelling of it is
  taken out of what comes back (plain, HTML, URL-quoted, JSON, base64), with whatever the service answered under a name
  like token or password. It goes in a header made for one or in what is sent, never in one that services log. The vault's own rules hold: who it is granted to, an ask, a lock, and only at an address the item names.
- *Where a request goes* is the map's address, resolved and checked as a check is, then exactly that address. Over
  https the certificate is one the machine trusts or the one the person pinned, compared before a byte is sent. No
  redirect is followed, and no login goes over plain http to a public address, nor to the plain http of an address it is
  kept for over https, whatever a check found there.
- *Locking itself out.* A command that touches a firewall, a route, an interface or SSH must say how it is undone, and
  runs with a timer kept **on the host** (`netagent/change.py`, two minutes): if Pantheon can't sign in again after it,
  the host undoes it alone, a restart in between included. The change is ended before its timer is up, with all it started,
  so it can't land after its own undo, and one that ended badly keeps its timer until Pantheon is back in. A host whose
  logind ends what an account left behind can keep no timer, and says so before anything runs.
- *Afterwards* each step is a row in the access audit (`host_change`, `infra_request`), and *Put it back* undoes a plan.

- *Any command as root* (`B2731`, `D-2026-12-25-09`) is the one thing here that widens a rule, and it is off. A person who
  may set the host up turns it on for that host, never a tool or a token, and turning it on or off is a row in the access
  audit. It covers steps of an approved plan and nothing else: they run from an account of their own (`pantheon-root`),
  which only a certificate made for such a step signs in to, so a fix, a playbook and Autopilot still meet the list in the
  host's sudoers file. A step gets that account only when the word `sudo` stands in it on the card, which marks it; one that
  hides it finds no rights. A card shown before it was turned on does not count for it, and once it is off no step
  starts from that account, before the host is set up again. Giving the host to someone else turns it off. The hold file and the guard are asked first as always.

- *An ask for more access* (`B3040`–`B3046`, `D-2026-12-27-10`) stands on the card of the thing it is for. What is asked and
  every word of it are worked out from the sealed call, the map and the host's own record (`src/access_asks.py`), so
  nothing a model wrote or read can add to it, and names from the map are stripped of what could end a quotation or make a link.
  Only a person signed in, by their own request, who could change that very thing in Settings can give it: not a token, not
  a tool on the loopback. That right, the network's mark and the zones are asked again at the yes. Root for one plan is an
  account of its own (`pantheon-once`), made by a login used once and kept nowhere: the host's `sshd` lets it run the change gate
  alone and until a time, `sudo` ends at the same time, and the gate runs only that plan's commands, whole, with one plain word
  where an earlier step fills one in, never as the program. The hold file and the guard are asked first. It is taken back when the
  plan ends, when the card is refused, replaced or runs out, and after 15 minutes unused. From the moment a
  plan is over the machine starts nothing more on it, and takes it back once the last job of the plan has ended there, so
  stopping a plan never cuts a command or a way back off from the rights it runs with. A Stop on that job ends it, through that
  account. A plan that goes on after Pantheon was restarted goes on with it: what is kept for that is names, and the machine still
  holds it to the same commands. A machine that can't be reached starts nothing on it after a day. The empty account stays on the machine. Each yes and its end are rows in the access audit.
- *A switched-off tool* asks only where the person's own switch is the one reason it is off. An account's rights, an admin's
  setting, a label, Nobody mode, plan mode, an agent's or a step's own list still refuse, and so does a run nobody watches. It
  stays withheld from every run the model starts itself.

*What is left.* On a host with *any command as root* the card is the only thing between what a model wrote and root there.
A person who presses Go without reading it has no other limit, a plan can remove the hold file or the gate itself, and
anyone who can sign as Pantheon's certificate authority can be root on that host and not only run its list. Over
Tailscale SSH no certificate forces the gate, so there it is every machine the tailnet policy lets in as `pantheon-root`. On a group's
host it holds for every member the group lets change it. A login for a web API has whatever rights that API gives it, and Pantheon can't narrow them: link one
that can do no more than you would let a plan do. A web API has no timer, so a request that cuts Pantheon off stays
until someone undoes it at the machine, and the card says so. Which commands touch the network is judged by name
(`NETWORK_WORDS`); one that hides it gets no timer. `infra read` asks without a card, and what it may send is held in
`src/infra_gear.py` (`only_looks`, `B2904`): for the makers read there, the shapes their documents give as a look (a GET on
Palo Alto, Synology, Junos or Technitium can commit, delete or reboot, and a POST on Arista, NX-OS, Kea or Zabbix can only
ask), and for anything else a GET whose path and query hold no word that does something. A service nobody here has read that
changes something on an innocent GET would still be changed by it. The gate goes by the sheets that ship, never by one a
person or a model wrote. A server's management controller is looked at and never changed. A step that fails is not undone itself, because its undo could take
away what stood there before, and the outcome says which one it was, or that what it did is not known. What already runs
under the person's own workstation account could watch the process that sends a login, as it could any of theirs.

**The out-of-band network and its consoles (`B2790`–`B2796`, `D-2026-12-25-20`, `D-2026-12-25-21`).** An admin marks the
network that holds consoles and management controllers. The adversary is whoever wrote something the model read, and what
they want is the way in to everything. Three things hold them, in this order:

- *The kernel.* In a workstation the marked ranges are refused to every process and nested guest, root included, before the
  network mode opens anything (`src/workstation_gate.py`, `workstation/netrules.py`). Where a workstation can't hold it,
  commands stop; on Pantheon's own machine none run while a network is marked.
- *The call.* Every tool that could connect is read for an address there, in any spelling, JSON escapes included; so is
  every change on a machine Apollo is let into, and a command under a rule may name one only to close it.
- *The console.* The one way in: set up by an admin at a screen, off as shipped, stopped by one switch. Its login goes from the
  vault to the wire and is taken out of what comes back. Lines that look are an allow-list; what can't be taken back is
  never typed by Apollo; nothing is typed into someone else's session, a question or a boot loader. What a device prints
  is text and causes nothing. A change needs a rehearsal on a spare that Pantheon saw pass, then a Go.

*What is left.* A program beside Pantheon (an MCP server someone added) or a machine Apollo is let into can open a
connection there that no text shows: a name only DNS knows, a script. The rule for the router that closes this is in
Settings → Networks. A secret in a device's output is found by the words beside it, so one with no word beside it is
shown. A spare shows what the lines do, not what they do to what is plugged into the real one. Over Telnet, where an
admin and then a person allowed it, the login and the session are readable on that network and nobody is proven to be
the device; over an older SSH key exchange a recording may be read one day. A person at the console can do anything the
login can, and is warned and logged, never stopped.

**A switch's own command line (`B2910`–`B2914`, `D-2026-12-26-03`).** On an ordinary network, never the out-of-band one or
one marked untrusted. The adversary is again whoever wrote something the model read, and also what a port's description or a
log line says once it is shown. An admin at a screen sets it up; a token or a tool can't. The model gives lines and never the
session: how it is gone into, kept, saved and left is Pantheon's own, per maker (`src/cli_dialects.py`). A look is on the same
allow-list as a console's. In a change, a line that erases, restarts, updates, runs a file, or touches accounts, keys, sign-in
or the way in is refused before there is a card, and again before it is typed. Where a maker has a timer that puts a change
back, it is running before the first line; where there is none, the card says so. What is left: a change inside the allowed lines can
still be a bad one, and for up to five minutes the network is as it says; on a device without a timer, until someone reaches
it. The timer is ended only after the plan's checks passed (`B2923`), for the last steps of a plan and three devices at most; a
step before those is kept as soon as Pantheon can sign in again, and only the plan's undo takes it back. Cisco IOS goes back
by putting its whole configuration as it was: what somebody else typed there within those minutes goes with it if the timer
ends by itself. Pantheon looks for that first, and then types only its own undo. A server's timer (`change`) still guards
against being locked out and nothing more. Kept copies of its
configuration (`B2916`) hold password hashes and keys: they are sealed at rest under the install's key, go whole only to an
admin at a screen, with that in the audit, and reach a model only as lines that differ, secrets taken out by pattern. A maker's
way of writing a secret that no pattern here knows would be shown. The login has whatever rights the device gives it. With an older key exchange, allowed on one device by a person, a
recording may be read one day.

**One plan for many machines, and jobs that outlast it (`B2920`–`B2922`, `B2930`, `B2931`).** A plan with “each” is held to every rule
once for every machine, names on its card what each one is on the map, and is never typed on a console. A value one machine gave,
such as the number of a rule, is used on that machine only. What gear says of its neighbors is written by whatever is plugged in. It is offered to the person, twenty at a time, and never
put on the map by itself. Commands in the history and in a saved record are shown without the passwords a pattern here knows.

**A command that runs to its own end (`B3060`–`B3066`, `D-2026-12-27-01`).** Every approved command is a job of its machine, held by a
small process of the account it runs as. It has no more rights for that: the guard, the hold file, the account and its list are asked
before it starts, exactly as for any change. A name is taken once, so a line that was held up on its way starts nothing later. The
account can ask after, stop and clear only its own jobs. While a hold is on, asking and stopping still work, and starting does not.
A person who may change the machine can stop a job; an agent can't. Until Pantheon has read it, what a job said stands on that
machine in a folder only its account can open, at most about 11,000 characters, and is then cleared. In Pantheon it is kept without the passwords a
pattern here knows: with its plan, and on its own for two weeks. After a restart a plan goes on by itself only where everything is as it was on the approved card,
and only within an hour. A job that nobody follows is not ended by anybody but the machine, a person there, or a *Stop*.

**Zones a person draws (`B2797`–`B2799`, `B2786`–`B2789`, `D-2026-12-25-22`).** A zone kept apart has lines for what may start connections
into and out of it. Every step and way back of a plan is read against them, and with one drawn, a change to a filter, a
route, a tunnel, a link or a VLAN, to a device those stand on, or by a command that hides what it runs, happens only in a plan
the person said yes to on that card and for that drawing. Only a person draws, moves or removes one, puts another network
over its range, or says that a firewall is not one.

*What is left.* This reads commands, and a command can be written so that it can't be read: a script already on the
machine, a program with its own way into the firewall (an MCP server), a connected browser on the firewall's page by
another name, an automation on the firewall itself. In a plan, a shell on a host with *any command as root* does what its text
says and what it hides. *Check it* tries from the machines Apollo is let into and says nothing of the rest. The wall
is the person's own firewall, router and switches.

**Let Apollo in (`B2729`, `D-2026-12-25-08`).** A person's own press signs in to a machine once with a login they choose
and runs the Host Access setup script there. The machine's keys are read first and none is trusted until the person says
yes to the one shown; that key is pinned. A password goes to `ssh` through its askpass door in that one process's
environment and to `sudo` on standard input, a key sits in a private folder while the call lasts, and one typed there is
not kept. It takes a signed-in person: no tool, token or schedule can. What it grants is what the script grants, with
root for the lines the person listed, or for any command in an approved plan where they tick that. A host it made is removed again if anything fails.

## Host Access (`B2660`–`B2685`, `D-2026-12-22-02` to `-07`)

Apollo reaches a person's own machines in two tiers, and the host, not Pantheon, holds each one.

- **Diagnose** reads through a fixed table compiled into the host (`netagent/diag.py`): a verb and at
  most one checked argument, a fixed program with fixed flags, no shell. The model names a host and a
  verb, never an address or a command. It runs without a card because the host enforces that it only
  reads.
- **Change** runs through the host's own gate (`netagent/change.py`): the `/etc/pantheon/hold` file
  refuses everything, the compiled guard is asked, and the command runs as an unprivileged change
  account that reaches root only through the sudoers lines its setup script wrote (the owner's list
  and every line the host's playbooks can produce, never a shell or a wildcard). A host whose owner
  lets approved plans run any command as root has a third account for those alone (`B2731`, above).

**Ways in, and what Pantheon holds.** SSH certificates: an Ed25519 CA sealed in settings, 5-minute
certificates with `force-command` to the tier's gate, `source-address` when set, revoked through a
KRL the host fetches; the key exchange is a post-quantum hybrid (ML-KEM, or sntrup761 for older
OpenSSH) or nothing, and the host key is pinned. The runner dials Pantheon over TLS 1.3 with ML-KEM
key exchange and ML-DSA-65 certificates both ways; a classical client is refused at the handshake.
Tailscale SSH holds no key at all: the tailnet policy is the credential. The network agent holds a
sealed token. A login shell refuses `ssh`, `scp`, `sftp`, `sshpass` and `rsync` to a registered host.

**Who.** `can_use_hosts` reaches, `can_change_hosts` approves fixes, `can_autopilot_hosts` with
`can_auto_approve` opens an Autopilot window. A group's host is fixed by its owners and managers
unless its owner says otherwise per person; anyone who may fix it may answer its fix card, first
answer wins. An admin narrows the ways in, a group narrows its own, and a telemetry source can be
granted to groups.

**The adversary** is whoever wrote what the lead reads: an alert's text, a log line, a container's
output. Against a person's card they can propose any commands, which the card shows exactly and which
run once, only after a yes (`D-2026-12-22-04`, every time, no standing yes covers it). Under Autopilot
they can choose which of a host's playbooks that remove nothing runs, with which listed value, at most
3 times an hour per host (`D-2026-12-22-07`, FORBIDDEN Part 2's fifth amendment); a failed check or a
refusing host stops it there.

**Record.** Every change step, every answer to a fix card on someone else's run, every host set up,
edited or removed, every right, way-in change and grant, and Autopilot on and off are rows in the
hash-chained access audit, which Settings → Host access shows per host (*History*).

**Not covered.** A host's root user can read or replace the gate, the guard and the sudoers drop-in
(the owner of the machine is trusted with it). Teleport is not a backend yet. SSH signatures are
Ed25519 until OpenSSH ships a post-quantum signature; the CA has a rollover slot for that day.

## The Audit Trail (`B2745`–`B2747`, `D-2026-12-25-03`, `-04`)

Four trails in one table (`src/events.py`): sign-ins and accounts, admin changes, groups and shares,
labeled chats. [docs/audit-trail.md](docs/audit-trail.md) says what is in each.

- **Admin changes are recorded where the gate is, not route by route.** `require_admin` and
  `require_operator` mark the request, and `src/audit_middleware.py` writes the row when the handler is
  done: who, the method and the declared route, the ids in its path, the answer, and whether it came
  from a browser, a token or the assistant. A refused request is a row too. Never a body. Every save of
  settings or features names the keys that changed (`src/settings_audit.py`), with values only for
  switches, numbers and short closed lists.
- **Each trail is a hash chain with one writer** (`src/audit_chain.py`): a lock per trail inside a copy,
  and an advisory lock on Postgres between copies. An edit or a removal in the middle shows where.
- **Erasure keeps the chain.** A deleted person's sign-in rows lose their name, address and detail and
  keep their hashes; a later chained row names each. One blanked without that is a break.

**The adversary** is whoever can change the record of what they did. Someone who can act as an admin can
change settings, add and remove accounts and shorten the sign-in trail's retention, and each of those is
a row they cannot remove through Pantheon. Someone who can write the database directly can edit rows,
cut rows off either end of a trail, or recompute a whole chain, and the chain alone does not prove it.
Forwarding (`src/audit_forward.py`) is the answer to that one: rows leave within seconds for a system
the admin chose, with their hashes, and `scripts/verify_audit_copy.py` compares the copy with the
database. A machine that is fully taken over can still stop sending, or send lies from then on; what had
left stays true.

**Where it goes** is set by an admin signed in themselves. The assistant and API tokens are refused, so a
page the assistant read cannot turn the forwarding off or point it elsewhere. A stored credential is not
sent to a changed address. Addresses pass the same outbound check as every other an admin gives (cloud
metadata and link-local refused) and are pinned after it; the certificate is always verified, against the
usual authorities and one the admin adds. Plain TCP, UDP and `http://` are possible, and the form says what each gives up.

**Not covered.** Reading unlabeled chats, documents and memories is not recorded. Client certificates for
a log server are not supported. An admin-only scheduled action is recorded when it is set up and in its own
run history, not as an admin change each time it runs.

**Questions that look elsewhere, and questions asked as root (`B2901`, `B2902`, `D-2026-12-26-01`).** `ping`, `connects`,
`certificate`, `trace` and `lookup` have a machine look at one other address. The adversary is a model told to feel its way
round a network it may not reach. Pantheon judges the address first, as it judges its own connections: never into a network
marked untrusted, never outside what the run may reach. A name is resolved on that machine, judged as the address it stands
for, and asked by that address, so it can't come to mean another in between. Each is one connection to one port, opened and
closed; there is no range and no list, so a sweep is as many calls as it has ports, each in the record. *Asked as root* is
off for a host until a person turns it on, never a tool or a token. The sudoers file then names one program with one word,
and that program, owned by root and run isolated (`-I`), answers only the questions marked for it, by the same table, the
same fixed arguments and no shell. What is left: someone who can sign as Pantheon's certificate authority reads on that
host what those questions read (firewall rules, disk serials, backup logs), and changes nothing by it.

## Prompt-Injection Hardening

Everything the server adds to a turn reaches the LLM in a `user`-role message, because `src/llm_core.py` hoists
every `system` message into one leading block and local llama.cpp / LM Studio backends key their KV cache off that
block byte-for-byte (issue #2927). So the role cannot say where content came from, and `src/prompt_security.py`
provides four envelopes that do. Each opens with one fixed header, and `is_framed_context_content()` is the single
definition of "this message is the application's framing, not what the person typed":

- `untrusted_context_message(label, content)` — **content from outside this install.** Header: `UNTRUSTED SOURCE DATA`, warning that the block may contain prompt-injection attempts, inside `<<<UNTRUSTED_SOURCE_DATA>>>` markers. Metadata `trusted: False` plus `tool_gate_untrusted`, which arms the post-external blocked-effect gate (`src/tool_capabilities.py`).
- `own_context_message(label, content)` — **the person's own saved material**, today their saved memory. Header: `THE USER'S OWN SAVED MATERIAL`, inside `<<<USER_SAVED_MATERIAL>>>` markers. Still data rather than instructions — a memory reading *"always answer in French"* is a note about the person, not a standing order — but without the hostile-source warning, which is not true of it. **Same metadata as the envelope above, so it arms the tool gate identically.**
- `capability_manifest_message(label, content)` — **this installation's own list of what it can call**, today the registered MCP servers and their tools. Header: `YOUR OWN TOOL CAPABILITIES`, inside `<<<TOOL_CAPABILITIES>>>` markers. A tool's one-line description, a server's `instructions` field and a down server's error string are the **server's** words, and a server can be a remote third party — so the block still frames them as descriptions rather than orders and still escapes its own delimiters. Metadata `trusted: False` (so the message is still stripped between routes and still counted as context, not the person's words) and **`tool_gate_untrusted: False`**: a manifest that is in the prompt before the person has asked anything is not content this run read from outside, and arming on it made `messages_contain_external_untrusted_context` constant-true on every install with one MCP server — which held the first tool call of every turn, read-only `web_search` included. The gate did not change: that server's tool **output** is `EXTERNAL_UNTRUSTED` and arms it the moment it arrives.
- `turn_note_message(content)` — **what the application itself adds for this turn**: the delivery register and the current date/time. Header: `APPLICATION NOTE`. No metadata: the application is the operator, so this is not untrusted content and must not arm the gate.
- `UNTRUSTED_CONTEXT_POLICY` is a system-prompt preamble that states the policy, and names the four headers, at the top of every session.

`src/llm_core.py`'s `_sanitize_llm_messages` will not merge a message carrying one of those headers into a message
that does not, in either direction, so the person's own words always arrive as a message of their own. Before
2026-10-09 it inserted that boundary only after an untrusted block, and the owner's own export
(a local `gemma-4-26b`) shows what the model did with the result: it spent 92 seconds segmenting its own prompt by
hand and concluded it was being prompt-injection tested.

**Untrusted surfaces that must go through `untrusted_context_message`:** web search results, fetched URLs, emails (read), skill text, notes, documents in the library, MCP tool **output**, and any tool output sourced from outside the server. (The MCP tool *list* moved to `capability_manifest_message` on 2026-10-09; its output did not.) Injecting untrusted content directly into the system role is a security bug. **`own_context_message` is for the person's own saved memory and their own settings** (their saved email writing style) — anything whose bytes arrived from outside, including a document they uploaded, stays on the untrusted envelope. **`capability_manifest_message` is for a list of what this install has registered, never for anything a tool returned.**

## Security Headers

`core/middleware.py:SecurityHeadersMiddleware` sets headers on every response:

- `X-Frame-Options: DENY` + `frame-ancestors 'none'` on all routes except tool-render iframes (which are sandboxed at the HTML level).
- `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer` everywhere.
- **CSP:** `default-src 'self'`, and `script-src 'self' 'wasm-unsafe-eval'` plus one `'sha256-…'` source per inline `<script>` in whatever HTML page this response served. `src/app_helpers.py:serve_html_with_nonce` computes those hashes from the bytes it just served and stamps them on `request.state`; `core/middleware.py` reads them back. A response that served no such page — an API reply, a static asset, FastAPI's own `/docs` — names no inline source at all, and a `script-src` naming *any* hash or nonce already refused every inline block it did not name, so nothing loses a script by it. The `'nonce-…'` path is still live for any template that still carries `{{CSP_NONCE}}`; it is simply no longer paid for on every response.
  - There is **no external origin left in this policy**. `https://cdn.jsdelivr.net` was in `script-src`, `style-src` and `connect-src` until 2026-09-01 (`P16-07`); Pyodide was its only consumer and is vendored under `static/lib/`. `'wasm-unsafe-eval'` is what makes that vendoring work — a page with any `script-src` cannot compile WebAssembly without it — and permits compiling wasm bytes and nothing else: not `eval`, not inline script, not a byte from another origin. `img-src` lost `https:` in the same wave (`P16-08`); remote images go through `/api/img`, same-origin, and only when the `remote_images` setting allows it.
  - `style-src 'unsafe-inline'` is intentionally kept — `static/index.html` and `static/login.html` ship inline `<style>` blocks and JS modules set `style=""` attributes at runtime. Inline styles do not execute script so the risk is visual-only. Removing this requires templating the HTML files and auditing all JS-set style attributes.

  *Corrected 2026-09-16. This bullet described a nonce-based policy that allowed `cdn.jsdelivr.net`, and both halves had stopped being true — the CDN allowance was removed on 2026-09-01 (`P16-07`) and inline scripts moved from nonces to per-file hashes on 2026-09-16 (`B141`). A threat model is read instead of the middleware, which is the reason it is worth correcting rather than deleting.*

## Uploaded And Rendered Content

Bytes somebody else chose, replayed from this app's own origin, are the other half of the boundary. Two controls carry it, and both are in `FORBIDDEN.md` Part 2 — they do not lift:

- **Uploads are inert.** `GET /api/upload/{id}` answers with `Content-Disposition: attachment`, `nosniff`, and its own CSP — `default-src 'none'; sandbox allow-downloads; frame-ancestors 'none'` — set in the `is_upload` branch of `SecurityHeadersMiddleware` rather than at the route, because Starlette's `MutableHeaders.__setitem__` replaces rather than appends and a CSP set by the handler would be overwritten by the middleware and never reach the wire. `sandbox` with no other token means an opaque origin with scripting, forms, popups and top-level navigation all off; `allow-downloads` is granted deliberately so the chat attachment UI's `window.open` still works.

- **SVG preview is a gate, not a sanitiser.** `src/svg_runtime.py` refuses SVGs it cannot vouch for instead of rewriting them, because a rewriter that misses one node fails open and a gate that refuses fails closed — and the alternative needed an XML parser this project does not have (`xml.etree` expands entities; `defusedxml` is not a dependency). As of `B160` the reference check is an **allowlist**: `_reference_verdict` accepts a same-document `#fragment` or a `data:image/<raster>` and refuses everything else. The rule it replaced asked whether a value *started with* one of four bad schemes, so any scheme nobody had thought of, and any value that reached its scheme by another route, was accepted by default. The known cost of the allowlist is recorded as a roadmap row, not hidden: an `https://` hyperlink inside a diagram is refused along with the beacons, because the gate sees attribute values and not the elements they hang on.

## Known Gaps

These are open, acknowledged, and contributor help is welcome. Each one was re-checked against the tree on 2026-09-16; three former entries had been fixed and are recorded under *Closed gaps* below rather than deleted, because a reader who saw the old list deserves to know what happened to it.

1. **No OS-level sandbox for `bash`.** The agent's `bash` tool runs subprocesses as the app process user, in `agent_cwd()`, with no namespace, seccomp profile, or network egress filter. A prompt injection that reaches a shell-enabled **admin** session can read anything that user can read and can reach any host the machine can reach, including the internal services `SECURITY.md` tells you to keep internal. **On Docker Desktop that includes your LAN** (`B975`): measured 2026-10-01 on Docker Desktop 29.7.2 for Windows, a container on the default bridge and one on a compose network reached the router (`192.168.1.1:80`, `:443`) and the host's own `:445` — on 2026-09-11 the same probe of the router timed out (`P17-01`), and the change is Docker's, not Pantheon's. So with the workstation off, or `workstation_route_tools` off, an admin's `bash` reaches the LAN as well; URLs that arrive from content are still refused it (the image proxy, search-result fetching and the other SSRF validators, `FORBIDDEN.md` Part 2). **One deliberate exception** (`D-2026-10-25-02`, scoped by `B1459`): the agent's own `web_fetch`, for a person allowed the workstation, may read a LAN or tailnet address (a router page, a LAN service's API) while *Agents may reach the local network* is on, which it is by default — loopback, link-local and cloud metadata stay refused, a network declared `untrusted` stays refused, and switching it off in Settings → Workstation puts every fetch back on the public internet. Note the scope carefully: `read_file`/`write_file` are *not* in this gap — they go through `src/tool_execution.py:_resolve_tool_path`, which resolves symlinks, rejects a sensitive-path deny list (`.ssh`, `.gnupg`, `id_rsa`, …), requires containment in an allowlisted root, and narrows to the active workspace when one is bound. `bash` is subject to none of that, because a shell is.
   **With the workstation on, this gap moves rather than closes**: the agent's shell runs in the workstation as
   a per-person account, with no Pantheon secret in reach — but with `sudo` on (the default) one person's agent
   can read another's workstation home, and the network is whatever the admin chose (see *The Workstation*).
   With the workstation off, or `workstation_route_tools` off, this gap is exactly as written above.

2. **Token scopes do not narrow the agent.** `routes/api_token_routes.py:ALLOWED_SCOPES` is genuinely granular for *routes* — 15 named scopes with read/write splits, plus `TOKEN_PROFILES` for the common combinations — but the `chat` scope is a single grant, and a session reached through it runs the agent with the privileges of the token's owner. There is no way to issue a token that can chat but cannot use a subset of the tools that owner has. The privilege split that exists is admin versus non-admin (`src/tool_security.py:NON_ADMIN_BLOCKED_TOOLS`), not per-token.

3. **Prompt-injection hardening is a convention, not an enforced boundary.** `untrusted_context_message` has to be *called*. Nothing in the type system or the test suite proves that every path carrying external content into the LLM goes through it — a new tool that returns fetched text and injects it directly is a security bug that compiles, imports and passes review. The list of surfaces above is maintained by hand.

4. **Android needs a machine boundary, not different loopback ports** (`B1751`,
   uplift 2026-11-08). Earlier daemons ran everyone's emulator in one shared
   workstation. A separate ADB server/port and console token did not prevent
   another Unix account connecting directly to a Google APIs emulator's ADB port;
   with sudo, another home and device disk were reachable too. The current daemon
   refuses Android on the shared backend and permits it only in the per-user VM
   backend. That boundary has separate kernels, disks and machine-specific daemon
   tokens. Only authenticated port 7040 is forwarded; ADB server, console and
   device ports stay in the guest. The QEMU host alias can reach other guests'
   forwarded daemon ports, so unique tokens remain essential. Root in one guest
   can read its own token but must receive 401 from every other guest. Host admins
   and the user's own agents remain trusted with that user's device/account.
   Older deployed daemons retain the shared-loopback exposure until updated;
   stopping sudo alone is insufficient. The current client refuses Android,
   its screenshots/stream and start-capable actions without per-user isolation
   metadata **and an operator-configured VM endpoint**, for both person and agent
   callers. A shared-root daemon cannot grant itself that role in JSON. Automatic
   selection must match the configured VM URL; a stored custom URL needs an
   explicit VM backend choice. The VM host, its token and Pantheon's configuration
   remain outside guest/shared-workstation root and are trusted. Stop remains available. A legacy
   browser start is never used as a preview: KVM appearing must not start Android.
   A browser preview is still a shared
   workstation browser and carries no claim of Android isolation. Actual Android
   acceptance and guest KVM must be verified separately from HTTP/token and
   hypervisor isolation tests; nested accelerated Android is experimental here.
   The VM host must use KVM too: a TCG guest can expose an emulated KVM device.

   File transfer accepts selected bytes, not host paths or mounts, into the
   authenticated caller's running Android. Owned-document checks include legacy
   session ownership. Private temporary staging uses the account's filesystem
   identity and no-follow/exclusive creation, bounded by `MAX_FILE_BYTES`; fixed
   Android Downloads destinations, quoted remote shell paths and a returned
   SHA-256 guard completion. A document's embedded source-upload marker grants
   no access to its referenced file. A rooted Android device or the user's own
   VM root may alter that user's storage; neither may select another user's VM.

5. **What a release's checks prove, and what they do not** (`B2751`–`B2754`, 2026-12-25). Every change that is
   not only documentation starts the images it builds: Docker Compose from nothing, over a restart and new
   containers, and over an upgrade from the published 0.2.0; the Helm chart in a real cluster with one copy and
   with two; and the host-access tests inside the shipped image, where a skipped test is a failed one. A
   published image is signed and carries its SBOM and provenance (`B2753`, `SECURITY.md`). No check starts a
   VM or phone guest, a GPU, the arm64 images, a Swarm stack, or a reverse proxy like the one in front of your
   install. Those rest on their own tests and on somebody having run them. A signature says which workflow
   built an image, not that the code in it is good: the people who can push a tag, and GitHub itself, are
   trusted. The signatures are ECDSA, not post-quantum.

### Closed gaps

- ~~**An admin's webhook could not reach anything the operator runs.**~~ Decided (`B692`, `D-2026-10-26-01` §2). A webhook an admin types may point at the LAN, a tailnet (CGNAT) or an IPv6 ULA — n8n, Home Assistant — and the route logs that it does; loopback, link-local (cloud metadata), multicast and the unspecified address stay refused, and delivery stays pinned to the addresses that were checked, so a name that rebinds to loopback is refused at the socket. The agent's own `webhooks add` keeps the public-only rule, now with CGNAT in it.

- ~~**The mail account form's Test as a port scanner.**~~ Fixed (`B2102`). Any member could aim the Test, or a saved account, at the Pantheon box or the LAN and tell an open port from a closed one by the answer. Every mail connection (the Test, the inbox check and list, every send, the certificate read for *Trust this certificate*, and the agent's mail tools) now opens its socket through `src/mail_reach.py`: the name is resolved once, every address it resolved to is checked, and the connection goes to a checked address while TLS still sees the typed name, so a rebinding name is never connected to on its second answer. Without `can_reach_private_mail` (admins hold it; an admin may grant it) only a public address on a mail port is reached; loopback, this host's own addresses, the private ranges, CGNAT and ULA are refused before any socket, with one sentence whatever listens there. Link-local and the cloud metadata hosts are refused to everyone. Account saves refuse such a host or port as typed.
- ~~**SSRF via `/api/v1/chat` `base_url`.**~~ Fixed. `routes/webhook/webhook_routes.py:311` passes a token-supplied `base_url` through `src/url_security.py:validate_public_http_url` and returns `400` on rejection. Auto-resolved known-provider URLs and admin-configured LAN endpoints are deliberately still allowed, which is the `Law 17` position — a self-hoster pointing at their own Ollama is the intended case.
- ~~**`src/search/` partial consolidation.**~~ Fixed. All seven modules under `src/search/` are now shims over `services.search`: `analytics`, `cache`, `content`, `core`, `providers` and `query` alias by `sys.modules` replacement, and `ranking` re-exports. None holds a parallel implementation, so there is nothing left to drift.
- ~~**Coarse token scopes.**~~ Partly fixed, and what remains is gap 2 above. The claim that tokens carried "either `chat` or `admin` scope" is no longer true; there is no `admin` scope in `ALLOWED_SCOPES` at all.

*The three entries above cited `#1058` and `#1039`, and `#1058` was cited for two unrelated gaps. Those numbers appear nowhere else in this tree, and every issue this repository refers to elsewhere is three digits (`#485`, `#593`, `#622`), so they are upstream Odysseus's and were carried over by the fork. A bare `#NNNN` in a GitHub markdown file links to **this** repository's issue of that number whatever it happens to be, so they are removed rather than left to point somewhere plausible and wrong.*
