# Deploying Pantheon

This is the guide for putting Pantheon on a server and keeping it there: what runs, where it can
run, what each target needs from the host, and what's shipped versus what's still on the roadmap.
The [setup guide](setup.md) covers first-run configuration, providers, GPUs, voice and HTTPS in
detail; this page is the layer above it. What Pantheon does once it's up is in the
[capabilities reference](capabilities.md).

> **Pantheon will stay free and open source, forever.** It doesn't matter if you're one person
> running inference on a single GPU or a multi-billion-dollar firm. If it's useful, use it. That's
> why I created it. *Panick*
>
> The licence is [AGPL-3.0-or-later](../LICENSE); [what that asks of you](#the-licence-in-a-deployment)
> is short.

**Status key used on this page.** **Shipped** means it's in `dev` and the files named are in the
repository. **In progress** means a branch is building it now. **Roadmap** means nothing is built
yet and the section describes what it will take, so you aren't surprised later. Nothing on this
page that's marked Roadmap has a file behind it.

---

## The shape of it

Pantheon is a set of services, not one process. Three layers, and the rule that ties them
together is that **virtual machines are never nested inside each other by Pantheon**:

| Layer | What lives there |
|---|---|
| **0, the host** | Bare metal, or a VM on ESXi, Proxmox or Hyper-V. Supplies the CPU's virtualization extensions (`/dev/kvm` on Linux). |
| **1, Pantheon's services** | The app and its helpers (`pantheon`, `chromadb`, `searxng`, `ntfy`), and one service per VM family: `workstation-vm` for Linux desktops, `android-vm` for phones, a future one for iOS (nothing built). Each family is its own container, so they're siblings. |
| **The VMs** | One per person per family. Alice's desktop and Alice's phone are two VMs side by side, each in its family's service, never one inside the other. Bob gets his own pair. An admin can instead put people on one shared desktop VM, an account each (see [Own desktop VM or a shared one](#own-desktop-vm-or-a-shared-one)); phones stay one per person. |

A container isn't a virtualization layer, so on a bare-metal Linux host each person's desktop and
phone run one hardware-virtualization layer deep: as fast as they're going to get. Every hypervisor
underneath (a Pantheon host that's itself a VM, or Docker Desktop's WSL2 VM) adds one level of
nesting, and nested virtualization costs real speed. Phones feel it most.

Splitting the families into separate services is deliberate:

- **Host allocation per family.** An admin sizes the desktop pool and the phone pool separately
  (CPUs, memory, how many run at once) instead of one container juggling everything.
- **Restart one piece without stopping the rest.** Rebuild the app, or the phone service, and
  everyone's Linux desktops keep running. Only restarting `workstation-vm` itself touches desktops.
- **Another family slots in.** The VM lifecycle interface is kept backend-agnostic, so iOS, or a
  driver that asks a hypervisor for sibling VMs directly, is a new service, not a rewrite.

### The services

| Service | What it is | Image | State it keeps | Privileges |
|---|---|---|---|---|
| `pantheon` | The app: web UI, API, agent loop, scheduler, mail pollers | `ghcr.io/impanick/pantheon`, published by each release, or built from `Dockerfile` | `./data`, `./logs` (bind mounts by default) | None added. Drops to `PUID`/`PGID`. |
| `chromadb` | Vector store for memory and document search | `chromadb/chroma:1.5.9`, pinned | `chromadb-data` volume | None added |
| `searxng` | Self-hosted web search | `searxng/searxng`, pinned | `searxng-data` volume | `CHOWN`, `SETGID`, `SETUID`, `DAC_OVERRIDE` only, everything else dropped |
| `ntfy` | Push for lock-screen approvals | `binwiederhier/ntfy:v2.38.2`, pinned | `ntfy-cache` volume | None added |
| `workstation-net` | Owns the network namespace the container workstation runs in, and the only thing allowed to write its firewall rules | `ghcr.io/impanick/pantheon-workstation`, published by each release, or built from `workstation/` | pairing volume | `NET_ADMIN`, `CHOWN`; all else dropped |
| `workstation` | Container backend for the desktop: one Ubuntu container, a Unix account and desktop per person. For hosts without KVM. | `ghcr.io/impanick/pantheon-workstation`, published by each release, or built from `workstation/` (always built with `WORKSTATION_PHONE=on`) | `workstation-homes`, Android SDK volume | No added capability, `NET_RAW` dropped, one device-cgroup rule for `/dev/kvm` |
| `workstation-debian` / `-fedora` / `-rocky` | The same desktop on another distro, for people who pick it. Off unless its profile is on. | `ghcr.io/impanick/pantheon-workstation:<version>-debian` (`-fedora`), published by each release, or built from `workstation/`; Rocky is built where it runs and does not build yet (`B2362`) | own homes and pairing volumes | as `workstation` |
| `workstation-vm` | VM backend for the desktop: a QEMU/KVM machine per person | `ghcr.io/impanick/pantheon-workstation-vm`, published by each release for amd64, or built from `workstation/vm.Dockerfile` | `workstation-vm` volume (each person's disk) | No added capability, no Docker socket, one device-cgroup rule for `/dev/kvm` (`c 10:232 rwm`) |
| `android-vm` | Phones: an Android VM per person, beside the desktops, on the host's KVM | `ghcr.io/impanick/pantheon-android-vm`, published by each release for amd64, or built from `workstation/android-vm.Dockerfile` | `android-vm` volume (each person's phone, SDK and keys), `android-vm-pairing` | Starts with `NET_ADMIN` only to write its own kernel rules, then every process runs as uid 500 with no capability. No Docker socket, one device-cgroup rule for `/dev/kvm` (`c 10:232 rwm`) |

None of the workstation services mounts the Docker socket, runs privileged or publishes a port.
The pairing token each one shares with the app lives on a named volume the app reads read-only.

A version tag publishes every image in this table except `chatterbox` and `workstation-rocky`, tagged with the release's
version, and the compose files pull that version (`.github/release-images.json` is the list;
`B2360`). Anything a release does not cover is built on the machine that runs it: Chatterbox, the
two VM images on arm64, a workstation with the phone tools on, and the Rocky workstation, which
does not build yet (`B2362`).

---

## Picking a target

| Target | Status | Use it when |
|---|---|---|
| [Docker Compose, one host](#docker-compose) | **Shipped**, the supported path | Almost always. A single big box runs everything, including every person's VMs. |
| [Compose plus a remote workstation](#a-workstation-on-another-machine) | **Shipped** | The desktops should live on a different machine (a Proxmox or libvirt VM, a spare box) from the app. |
| [Pantheon on a hypervisor host](#hypervisor-hosts) | **Shipped** (it's Compose, inside a VM) | Your estate is ESXi, vSphere, Proxmox or Hyper-V and Pantheon gets a VM like everything else. |
| [Windows with Docker Desktop](#windows-and-docker-desktop) | **Shipped**, for development | A workstation or laptop. Fine for building and testing, not where you want people's phones. |
| [Docker Swarm](#docker-swarm) | **Shipped** (`deploy/swarm/`) | You already run Swarm. The app and its helpers run as a stack; the workstations and VMs run with Compose on a KVM node joined to it. More than one copy of the app on PostgreSQL. |
| [Kubernetes and k3s](#kubernetes-and-k3s) | **Shipped** (`deploy/helm/pantheon`) | You run k3s or Kubernetes. One Helm chart for the whole family; the VMs need KVM on their node. More than one copy of the app on PostgreSQL. |
| [Direct hypervisor backend](#direct-hypervisor-backend) | **Roadmap** | You want each person's desktop and phone created as real VMs on vSphere, Proxmox or KubeVirt, with HA and migration. |

### One replica of the app

Whatever the target, run **exactly one** `pantheon` container. It's not a stateless web tier:

- The database is SQLite in `./data/app.db` by default, opened in WAL mode by one process.
  `DATABASE_URL` also takes a PostgreSQL URL (`postgresql://user:password@host:5432/pantheon`),
  and CI's `postgres` job makes, upgrades and serves the app from a PostgreSQL 19 database on
  every change. A PostgreSQL database an older Pantheon made gets the columns added since when
  the app starts. More than one copy needs PostgreSQL: SQLite is one file for one process.
- The mail pollers (`PANTHEON_INPROCESS_POLLERS`), the scheduled-task runner
  (`PANTHEON_INPROCESS_TASKS`) and the nightly sweeps run inside the app. On PostgreSQL they run
  on one copy only, whichever holds the *duties lease* (the `leader_leases` table): it renews the
  lease every ten seconds, a copy that stops gives it up, and if the holder disappears another
  copy takes it within thirty. A copy that finds its lease taken while it was out of touch stops
  itself so it restarts as a follower. `PANTHEON_REPLICA_ID` names a copy in that table (the
  host name and process by default). On SQLite there is no lease: everything starts as before.
- Copies on PostgreSQL share one data directory (`./data`): accounts, roles and sign-ins are read
  from it again when another copy changed them, and every write holds a lock on the file, so an
  account made or a sign-out done on one copy holds on the others. That directory has to be the
  same files for every copy: one host's folder, or a `ReadWriteMany` volume.
- A request about tasks (`/api/tasks`, `/api/workflows`, Apollo's task runs, an agent's test run)
  that reaches a copy without the lease is passed to the copy that holds it, with the person's
  cookie, because that copy runs them. The lease records where to reach it:
  `PANTHEON_REPLICA_ADDRESS`, or this host's IP and `PANTHEON_REPLICA_PORT` (7000). If the holder
  doesn't answer, the person gets a 503 asking them to retry, and a new holder takes over within
  thirty seconds.
- A background job and a step of an agent's turn belong to the copy that runs them: only that copy
  says how they ended. When a copy stops, the one holding the lease ends what it left and tells its
  chats. Each copy keeps a row of its own beside the lease (`copy:<its name>`) for this.
- Approvals in a chat, live agent runs and the workstation sessions they drive stay in the copy that
  started them, so a person's requests have to keep reaching the same copy. With more than one
  copy, each signed-in person gets a `pantheon_route` cookie, the same value on every copy and
  different for each person (`B2464`), and the router in front of the copies (the Swarm stack's,
  and the chart's when `app.replicas` is above one) sends every request carrying it to one copy,
  the desktop's WebSocket included. On SQLite no cookie is set.
- The Code window's live editing is kept by the copy holding the lease too: every editor's
  `/api/code/live/` request is passed to it, so everyone in a file meets in one document whatever
  copy serves them. The rest the copies tell each other over a line between them (`B2569`): which
  chat holds which file, who has a file of a Code project open, and an agent's tool on one copy
  asking the copy with the documents to write them out first. On PostgreSQL the line is the
  database's own `LISTEN`/`NOTIFY`, on a connection of its own; set `PANTHEON_BUS_URL` to a
  `redis://` (or `rediss://`) URL to use a Redis server instead, to another `postgresql://` URL, or
  to `off`. Nothing is kept on the line and it carries ids, paths and names only. `/api/ready`
  reports it under `bus`: which line, whether it is up and how many other copies were heard from.

What isn't shared yet, so plan around it with more than one copy:

- An agent's own calls to task routes run on the copy the agent runs on.
- Rate limits and the audit log name the closest proxy unless the app believes it: set
  `FORWARDED_ALLOW_IPS` to your proxies' addresses (the router's and your TLS proxy's; on Swarm the
  `pantheon` overlay network, on Kubernetes the pod network). A request one copy passes to another
  is named after the first copy unless that range covers it too.
- When a copy stops or one is added, the people it had move to another copy: what they had open
  there is gone, as on a restart, but they stay signed in. On Kubernetes the router hashes
  consistently, so only the people of the copy that changed move; on Swarm most people move.
- Copies talk to each other in plain HTTP, so keep them on a private network.
- The mail cache and scheduled sends (`data/scheduled_emails.db`) are a SQLite file in the shared
  directory, which every copy writes under SQLite's own file locks. SQLite on network storage is
  fragile: give `./data` a volume whose locks work (not NFS without locking).

On SQLite, scale up, not out: more cores and memory on the host, more VMs per family, and a cold
standby restored from a backup to survive a host failure. On PostgreSQL, with a data directory every
copy mounts, run more copies: the [Swarm stack](#docker-swarm) takes `PANTHEON_REPLICAS`, the
[chart](#kubernetes-and-k3s) `app.replicas`.

---

## Host requirements

**CPU virtualization.** VT-x or AMD-V, enabled in firmware, with the `kvm_intel` or `kvm_amd`
module loaded. Without it the desktop falls back to QEMU's TCG emulator (it works, about ten times
slower, and the Settings panel says so) and there are no phones.

```bash
grep -cE 'vmx|svm' /proc/cpuinfo   # > 0: the CPU has it
ls -l /dev/kvm                     # exists: the kernel exposes it
lsmod | grep kvm                   # kvm_intel or kvm_amd is loaded
```

`workstation-vm` doesn't need `/dev/kvm` passed in as a device. If the node isn't in the container,
it makes it (`mknod` is a default Docker capability) and opens it; the compose file's device-cgroup
rule is what lets that open succeed. On a host without KVM the open fails and the VM runs on TCG,
said out loud, instead of the container refusing to start. `PANTHEON_WORKSTATION_VM_ACCEL` forces
`kvm` or `tcg` if you'd rather it fail than fall back.

**Memory.** Budget it per running VM, plus the app. The defaults you'll be sizing against:

| Knob | Default | Who sets it |
|---|---|---|
| Desktop VM memory | Sized from the host, or what an admin chooses in Settings → Workstation (1 GiB to 256 GiB), else `PANTHEON_WORKSTATION_VM_MEMORY_MIB` | Admin |
| Desktop VM processors | The admin sets the pool (`workstation_vm_cpus_max`, 1 to 64, empty for all of the host's); each person picks their own count within it, applied on their machine's next start. `PANTHEON_WORKSTATION_VM_CPUS` (2) is the default for someone who hasn't picked. | Admin sets the ceiling, each person picks under it |
| Own VM or shared VM | `workstation_vm_placement` (`own` or `shared`) for people with no desktop yet, and `workstation_vm_placement_people` for each person by name. Settings → Workstation. | Admin |
| Desktop VM disk | `PANTHEON_WORKSTATION_VM_DISK_GIB=20` per machine (the shared machine is one disk for everyone on it) | Operator |
| Desktops running at once | `PANTHEON_WORKSTATION_VM_MAX_RUNNING=auto` | Operator |
| Idle desktop powered off after | `PANTHEON_WORKSTATION_VM_IDLE_MIN=30` minutes | Operator |
| Phone memory | `PANTHEON_ANDROID_VM_PHONE_MEMORY_MIB` each, sized from the host when empty | Operator |
| Phone processors | `PANTHEON_ANDROID_VM_PHONE_CPUS=4` each | Operator |
| Phones running at once | `PANTHEON_ANDROID_VM_MAX_RUNNING=auto` (sized from the host's memory) | Operator |
| Whole phone service | `PANTHEON_ANDROID_VM_SERVICE_CPUS`, `PANTHEON_ANDROID_VM_SERVICE_MEMORY` (0: no limit beyond the host's) | Operator |

A VM holds on the host only what its guest is actually using and gives freed pages back, so the
memory setting is a ceiling, not a reservation. Plan for the ceiling anyway on a shared box. If the
model server (vLLM, llama.cpp, Ollama) runs on the same host, its weights and KV cache come out of
the same pool. Measure the app and helpers on your own host with `docker stats` after a day of use;
a number written here would be wrong for your workload.

### Own desktop VM or a shared one

On the `vm` backend each person's desktop is either a VM of their own or an account on one VM
several people share. A dedicated server can give everyone their own machine; a small box can keep
most people on the shared one and give a machine of their own only to whoever needs the power.

- **The default** (`workstation_vm_placement`, Settings → Workstation → New people's machine) is
  for people who don't have a desktop yet. It ships as `own`. Changing it moves nobody who already
  has one.
- **Each person** (`workstation_vm_placement_people`, Settings → Workstation → Each person's
  machine) overrides the default by username. Moving someone to the shared machine powers their own
  VM off cleanly and keeps its disk, so moving them back finds their files where they left them.
- **The shared machine** is one VM named `shared` on the `workstation-vm` volume, sized like any
  other: the admin's memory, every processor in the pool. Sudo is off there whatever the sudo
  switch says, `/proc` hides other people's processes, and each person's home and projects folder
  are closed to everyone else by Unix permissions alone. Restart and reset act on that person's
  desktop and home, not the whole machine. Saving a starting point and choosing processors need a
  machine of one's own.
- **Phones** are unchanged: one Android VM per person in `android-vm`, wherever their desktop is.

Only the VM host takes a placement. The container backend is already one shared machine, and a
remote workstation is whatever the operator runs there. Spreading desktops over several
workstation hosts is planned, not built.

**Disk.** Each person's desktop is a copy-on-write disk on the `workstation-vm` volume, up to
`PANTHEON_WORKSTATION_VM_DISK_GIB`. The Ubuntu base image is made once, on first use. The Android
SDK and system images are several gigabytes and are downloaded once, after the operator accepts
Google's SDK licence. Put Docker's data root on fast local storage, not a network share.

**GPU** is optional and only for model serving, image generation and the Chatterbox voice:
`docker/gpu.nvidia.yml` or `docker/gpu.amd.yml`, covered in the [setup guide](setup.md).

---

## Docker Compose

### First run

<!-- which-checkout -->
> **Which checkout.** These lines clone `dev`, because the version it carries is not released yet and
> the last release, `v0.2.0`, is far behind it. `up` looks for ready-built images, finds none for this
> version (`not found`, `denied`), and builds them from the checkout instead: about 15 minutes on four
> cores and 10 GB of disk the first time. Once the release is out, these lines name its tag and the
> same `up` downloads its images.
<!-- /which-checkout -->

Linux or macOS:

```bash
git clone --branch dev https://github.com/ImPanick/pantheon.git
cd pantheon
cp .env.example .env
docker compose up -d
```

Windows (PowerShell):

```powershell
git clone --branch dev https://github.com/ImPanick/pantheon.git
Set-Location pantheon
Copy-Item .env.example .env
docker compose up -d
```

Open `http://localhost:7000` once `docker compose ps` shows `pantheon` as `healthy`. That takes 35
to 60 seconds on a cold host: the app binds its port only after it's loaded embeddings, the vector
store and the MCP layer. The healthcheck asks `/api/ready` for a real answer, so `healthy` means
the database answers and the data directory takes a write, not just that a process exists.

Set `PANTHEON_ADMIN_PASSWORD` in `.env` before the first start to have the admin account made for
you; otherwise the first visit asks for it.

### Rebuild one service at a time

This is the payoff of splitting the stack. Build the service, then recreate only it:

```bash
docker compose build pantheon
docker compose up -d --no-deps pantheon
```

The same two lines work in PowerShell. `docker compose up -d --build <service>` also works, but
without `--no-deps` Compose will start (and, if their config changed, recreate) the services it
depends on. `--no-deps` makes it touch exactly the one you named.

What a restart of each service interrupts:

| Service | Restarting it interrupts | Doesn't interrupt |
|---|---|---|
| `pantheon` | Agent turns in flight, open browser tabs reconnect | Every desktop and phone, and what's running in them |
| `workstation-vm` | Every person's desktop VM. Each is shut down cleanly (`stop_grace_period: 2m`), because its disk is someone's work. | The app, the phones |
| `android-vm` | Every person's phone, each shut down cleanly (`stop_grace_period: 2m`) | The app, the desktops |
| `workstation` | The container-backend desktops | The VM backend |
| `workstation-net` | The container-backend desktops: `workstation` lives in its network, so Compose restarts it too | The VM backend |
| `chromadb`, `searxng`, `ntfy` | Memory search, web search, push, for the seconds they're down | |

On a release install, `docker compose pull` fetches the new release's images before the
per-service `up`. On a source checkout, run `docker compose build --pull` instead, or the old
image keeps running.

### Updating the app with a verified deploy

```bash
git pull
./scripts/pantheon-deploy run
```

`pantheon-deploy` builds, recreates the app, waits for `healthy` rather than sleeping a guessed
number of seconds, then verifies the routes, that every built-in MCP server imports in a fresh
interpreter, that the boot log has no traceback, and that the bytes in the image are the bytes in
git. It tags the image it replaces, and `./scripts/pantheon-deploy rollback` puts it back. It
won't roll back on its own, because schema migrations are forward-only and rolling back data is a
decision for you, not a script. Details in the [setup guide](setup.md#deploying-an-update).

If your policy only runs signed images, the setup guide has
[the one line that checks ours](setup.md#check-that-an-image-is-ours), and Kubernetes admission
tools (Kyverno, Sigstore's policy controller) take the same identity and issuer.

### Prove an install works

`scripts/deploy-smoke.py` uses a running install the way a person does on the first day, then checks
that all of it is still there after whatever you did next. It needs only Python, it works on any
target on this page, and CI runs it on every change (*Clean install boots*).

**It is for a new, empty install**: it makes the first admin account itself.

```bash
python3 scripts/deploy-smoke.py seed   --url http://127.0.0.1:7000 --state smoke.json
docker compose down && docker compose up -d      # or a reboot, an upgrade, a restore
python3 scripts/deploy-smoke.py verify --url http://127.0.0.1:7000 --state smoke.json
```

`seed` makes the account, turns two-factor sign-in on, saves a provider with a key, makes an API
token, a note and a chat. `verify` checks that the browser session, the password with a fresh code,
the key, the token and what was written all still work. `smoke.json` holds what it made up, passwords
included, so delete it when you are done.

### Profiles and overlays

Optional services sit behind profiles, set in `.env`:

```bash
COMPOSE_PROFILES=debian,fedora,rocky   # extra desktop distros people can pick
COMPOSE_PROFILES=chatterbox            # the GPU voice, with the NVIDIA overlay
```

Optional behaviour comes from overlays in `docker/`, listed in `COMPOSE_FILE`:

| Overlay | Adds |
|---|---|
| `docker/gpu.nvidia.yml`, `docker/gpu.amd.yml` | GPU passthrough for model serving and image work |
| `docker/android-host.yml` | Points the app at the native Android host worker (added for you by the bootstrap below) |
| `docker/workstation-remote.yml` | Uses a workstation on another machine and starts none locally |
| `docker/portable-storage.yml` | Named volumes instead of bind mounts, for Docker Desktop on Windows and macOS. Fresh installs only. |
| `docker/host-docker.yml` | Mounts the host's Docker socket into the app. High trust, off unless you mean it. |

**The separator differs by OS.** Compose splits `COMPOSE_FILE` on `:` on Linux and macOS and on
`;` on Windows:

```bash
COMPOSE_FILE=docker-compose.yml:docker/gpu.nvidia.yml        # Linux, macOS
```

```powershell
COMPOSE_FILE=docker-compose.yml;docker/gpu.nvidia.yml        # Windows
```

### Host access

What Apollo needs to reach your machines (Settings → Host access; [setup](setup.md#host-access--apollo-asks-your-machines-how-they-are)):

- **SSH certificates** need nothing in Compose: the app's own OpenSSH client dials out. Hosts
  fetch the revocation list from Pantheon's address, so they must reach it.
- **The runner** needs a port a host can dial in on: set `PANTHEON_RUNNER_PORT` (and
  `PANTHEON_RUNNER_ADDRESS`, the name hosts use) in `.env`, publish that port, and let only the
  hosts that dial it reach it. Its TLS terminator requires OpenSSL 3.5 for ML-KEM and ML-DSA,
  which the image has.
- **Tailscale SSH** is the `tailscale` profile: `COMPOSE_PROFILES=tailscale` with
  `PANTHEON_TAILSCALE_AUTHKEY` in `.env`. The sidecar shares the app's network namespace, runs in userspace with
  no capabilities, and serves SOCKS5 on `127.0.0.1:1055` (`PANTHEON_TAILSCALE_SOCKS`). On Swarm and
  Kubernetes the variables are passed through; run the sidecar beside the app yourself.
- **More than one copy:** every copy listens for runners and answers from the shared queue;
  only the copy holding the `duties` lease runs Autopilot and its clock.

### Phones

**Shipped:** `android-vm`, a Compose service of its own beside `workstation-vm`, running one
Android VM per person on the host's KVM, with its own pool of processors, memory and running
phones that an admin sets independently of the desktops'. It comes up with the rest of the stack.
Nothing of Google's is in its image: an admin accepts Google's Android SDK licence once, at a
terminal on the host, and until then it downloads nothing and every phone shows the command:

```bash
docker compose up -d --build
docker compose run --rm android-vm accept-license
```

A phone never runs inside a desktop VM, whatever the desktop's backend. Without KVM in Docker
(a Mac), the phone runs on a small native host worker beside Docker instead, which uses WHPX on
Windows and Hypervisor.Framework on macOS; `docker/android-host.yml` points the app at it and keeps
`android-vm` from starting:

```bash
python3 -m workstation.native_android.bootstrap up --app docker --compose -- up -d --build
python3 -m workstation.native_android.bootstrap down --compose -- down
```

```powershell
py -3 -m workstation.native_android.bootstrap up --app docker --compose -- up -d --build
py -3 -m workstation.native_android.bootstrap down --compose -- down
```

The contract every VM service follows is in [VM services](vm-services.md); the host worker's
walkthrough is the [Android host guide](android-host.md).

### A workstation on another machine

**Shipped.** The desktops don't have to live on the Pantheon host. On the other machine (a Proxmox
or libvirt VM, a spare box with KVM):

```bash
sudo python3 workstation/install.py
```

It installs the workstation daemon and prints the lines to add to Pantheon's `.env`: the overlay,
the URL, a token and the certificate's SHA-256 fingerprint. Pantheon pins that certificate and
refuses to send the token over plain HTTP to a public address. Then `docker compose up -d` and
Settings → Workstation → On. With this overlay, no local workstation service starts.

### Exposing it

The app binds to `127.0.0.1:7000` by default. For anything beyond one machine, put it behind a
TLS-terminating reverse proxy and set:

```bash
APP_BIND=127.0.0.1                         # loopback, with the proxy on the same host
ALLOWED_ORIGINS=https://pantheon.example.com
SECURE_COOKIES=true
OAUTH_REDIRECT_BASE_URL=https://pantheon.example.com   # only for remote MCP OAuth
```

For post-quantum key exchange between browsers and the proxy, see
[HIPAA-ready controls](hipaa-ready.md#post-quantum-readiness).

The live desktop and phone streams are WebSockets, so the proxy has to pass `Upgrade` and
`Connection` headers. Path prefixes, HTTP/2 and LAN or tailnet HTTPS are in the
[setup guide](setup.md#private-or-proxied-deployments).

Never publish `chromadb`, `searxng`, `ntfy` or a model server's port to the internet. They bind to
loopback for a reason.

### Operating it

- **Backups:** `docker compose exec pantheon python scripts/pantheon-backup snapshot` takes a
  consistent snapshot through SQLite's own backup API, safe while the app runs, and seals it with
  a passphrase you choose. Schedule it, ship the file off the box, and keep the passphrase
  somewhere else. On Kubernetes, `--out -` streams it out of the pod. See
  [backup and restore](backup-restore.md). Desktop disks live on the `workstation-vm` volume and
  are backed up with your Docker volume tooling, not this script.
- **Health:** `GET /api/ready` answers without a sign-in, `{"ready": true}` with 200 or 503.
  Docker doesn't restart an unhealthy container (`restart: unless-stopped` acts on exit), so alert
  on it.
- **Metrics:** `PANTHEON_METRICS_ENABLED=1` and `GET /metrics` in Prometheus format, scraped with
  an API token scoped `metrics:read`. Or push with `PANTHEON_OTLP_ENDPOINT`. See
  [metrics](setup.md#metrics--pointing-prometheus-and-grafana-at-pantheon).
- **Telemetry in:** `docker compose --profile telemetry up -d` starts the bundled Prometheus
  that pushed telemetry lands in (no published port; Settings → Telemetry → Receive turns the doors
  on). Retention is `PANTHEON_TELEMETRY_RETENTION` (15d) and `PANTHEON_TELEMETRY_RETENTION_SIZE`
  (10GB). The Swarm stack and the Helm chart do not carry it yet; there, run Prometheus yourself
  and set `PANTHEON_TELEMETRY_STORE`. See
  [telemetry](setup.md#telemetry--the-agent-reads-your-prometheus-or-grafana).
- **As a systemd unit:** `pantheon-ui.service` for a native install, which waits for `/api/ready`
  before calling itself started.

---

## Windows and Docker Desktop

This is a development setup, and a good one for that. Know what's underneath it:

- **Docker Desktop's containers run inside WSL2, which is a Hyper-V VM.** Every Pantheon VM is
  therefore nested once. Desktops are usable. A phone running inside a desktop VM (the fallback
  above) is nested twice, and that's where boots crawl. Use the native Android host worker on
  Windows (WHPX), which runs the phone directly on Windows's hypervisor, and `android-vm` will
  keep phones out of the desktops once it lands.
- **KVM inside WSL2 needs nested virtualization.** On Windows 11 it's on by default; to be explicit,
  put this in `%UserProfile%\.wslconfig` and run `wsl --shutdown`:

  ```ini
  [wsl2]
  nestedVirtualization=true
  memory=48GB      # what WSL2, and so every container and VM, may use in total
  processors=12
  ```

  `memory` caps everything Docker runs, VMs included, so size it for the desktops and phones you
  want running at once.
- **The native phone host uses the Windows Hypervisor Platform.** Turn it on once, from an elevated
  PowerShell, and reboot:

  ```powershell
  Enable-WindowsOptionalFeature -Online -FeatureName HypervisorPlatform -All
  ```

- **`COMPOSE_FILE` uses `;`** between files, as above.
- **Bind mounts from NTFS can't hold SQLite's write-ahead log** reliably; Pantheon detects that and
  falls back to `delete` journal mode, and says so once in the log. `docker/portable-storage.yml`
  keeps data on named volumes inside WSL2 instead, for fresh installs.

---

## Hypervisor hosts

Running Pantheon itself in a VM is ordinary Compose inside that VM. The one thing the hypervisor
has to do is pass the CPU's virtualization extensions through, or every desktop drops to TCG and
there are no phones. Each Pantheon VM is then one level of nesting.

**VMware ESXi / vSphere.** Edit the VM, CPU, and tick *Expose hardware assisted virtualization to
the guest OS*, with the VM powered off. That's `vhv.enable = "TRUE"` in the `.vmx`. Give the VM
enough vCPUs and memory for the desktops and phones you want running at once, on top of the app.

**Proxmox VE.** Set the VM's CPU type to `host`, so the guest sees VT-x or AMD-V, and make sure the
Proxmox node has nested KVM on:

```bash
qm set <vmid> --cpu host

cat /sys/module/kvm_intel/parameters/nested   # Intel: Y or 1 means on
cat /sys/module/kvm_amd/parameters/nested     # AMD

# if it's off (stop the VMs on that node first):
echo "options kvm_intel nested=1" > /etc/modprobe.d/kvm-nested.conf   # or kvm_amd
modprobe -r kvm_intel && modprobe kvm_intel                            # or kvm_amd
```

**Hyper-V (Windows Server).** With the VM off, from an elevated PowerShell:

```powershell
Set-VMProcessor -VMName pantheon -ExposeVirtualizationExtensions $true
```

**Bare-metal Linux is the best host for phones.** No nesting at all: each person's desktop and
phone run on the host's KVM directly. If your estate is all hypervisors, the next best option is
to keep the app in a VM and give the desktops their own machine with the
[remote workstation](#a-workstation-on-another-machine).

### Direct hypervisor backend

**Roadmap.** Today Pantheon makes each person's VMs itself, with QEMU, inside its VM-family
services. The design keeps that VM lifecycle (create, start, stop, reset, health) behind an
interface that doesn't assume QEMU, so a later driver can ask a hypervisor's API to create each
person's desktop and phone as sibling VMs on a cluster: Proxmox, vSphere/vCenter, or KubeVirt on
Kubernetes. That's what gets you HA, live migration and the cluster's own resource pools, with the
VMs at layer 1 on the cluster instead of nested inside Pantheon's host. None of those drivers is
built.

---

## Docker Swarm

**Shipped** (`B2457`). Two files, because Swarm can't run the workstation family: a Swarm service
takes no device, no shared network namespace (`network_mode: "service:"`) and no `shm_size`, and
the VMs need the first, the container workstation the second, and both the third.

- **`deploy/swarm/pantheon-stack.yml`**, the stack: `pantheon` (one copy unless you
  [ask for more](#more-than-one-copy-on-swarm)) behind `router`, then `chromadb`, `searxng` and
  `ntfy`, pinned to the node labelled `pantheon.data=true`, on an overlay network named `pantheon`.
  The app is also on a second, attachable one named `pantheon-machines`, where nothing else of the
  stack's is. Images are the release's, as Compose pulls them.
- **`docker/swarm-vm-node.yml`**, a Compose overlay for the KVM node: the workstations and VM
  services from `docker-compose.yml`, joined to `pantheon-machines` under the names the app already dials
  (`workstation`, `workstation-vm`, `android-vm`). Compose runs them, so the device rule, the shared
  namespace and `/dev/shm` work exactly as on one host.

Pairing can't go through a shared volume across two nodes, so `deploy/swarm/setup.sh` writes each
daemon's token once. The stack hands the app those files as secrets at the paths Compose mounts its
pairing volumes on, and the KVM node's daemons read the same files from their pairing directories.

On the node that keeps the data (a manager, or label it from one):

```sh
sudo deploy/swarm/setup.sh data          # /srv/pantheon/{data,logs,pairing}, labels the node
docker stack deploy -c deploy/swarm/pantheon-stack.yml pantheon
```

On the KVM node, with the same checkout and `/srv/pantheon/pairing` copied over at the same path:

```sh
sudo deploy/swarm/setup.sh vm-node
COMPOSE_FILE=docker-compose.yml:docker/swarm-vm-node.yml docker compose up -d
```

Things that differ from Compose on one host:

- **The router listens on every address of the data node** (host mode on `APP_PORT`, 7000 by
  default), and the app itself publishes nothing. Swarm can't bind `127.0.0.1` the way Compose
  does. Firewall it or put a TLS proxy in front, and set `ALLOWED_ORIGINS` and `SECURE_COOKIES`
  for the address people use, and `FORWARDED_ALLOW_IPS` to the `pantheon` network's range so the
  app sees people's addresses rather than the router's.
- **Paths are absolute.** `APP_DATA_DIR` and `APP_LOGS_DIR` default to `/srv/pantheon/data` and
  `/srv/pantheon/logs`, `PANTHEON_PAIRING_DIR` to `/srv/pantheon/pairing`.
- **The projects folder is shared.** Each workstation mounts `$APP_DATA_DIR/projects`. When the KVM
  node isn't the data node, point its `APP_DATA_DIR` at a share (NFS or the like) whose `projects`
  folder is the data node's.
- **No `host.docker.internal`.** Point `LLM_HOSTS` at your model server's real address.
- **Chroma, SearXNG and ntfy publish no port.** The app reaches them on the overlay. Publish one
  yourself if you need it from outside.
- **Updating a stack from before `pantheon-machines`:** deploy the stack first, which makes the
  network, then run `docker compose up -d` on the KVM node. Until you do, the machines stay on
  `pantheon` and keep working there, beside Chroma.
- If Compose on a worker node says the `pantheon-machines` network can't be found, attach one
  container to it first so the node learns it:
  `docker run --rm --network pantheon-machines busybox true`.

### More than one copy on Swarm

**Shipped** (`B2464`). With `DATABASE_URL` on PostgreSQL, deploy the stack again with
`PANTHEON_REPLICAS` set:

```sh
DATABASE_URL=postgresql://pantheon:secret@db:5432/pantheon PANTHEON_REPLICAS=3 \
  docker stack deploy -c deploy/swarm/pantheon-stack.yml pantheon
```

Copies run on nodes labelled `pantheon.app=true`; `setup.sh data` labels the data node, so by default
they all run there. To spread them over more nodes, mount the data node's `APP_DATA_DIR` and
`APP_LOGS_DIR` on each at the same paths, from storage whose file locks work (NFS with locking,
CephFS), and run `sudo deploy/swarm/setup.sh app` there; it refuses a plain local directory, which
would be a second Pantheon sharing only the database. `docker service scale` works too, until the
next `docker stack deploy` sets the count back.

The router is `nginx` from `deploy/helm/pantheon/files/router.conf.template`, the file the chart
uses. One router runs, on the data node: two would each see the copies in their own order and send
one person to two copies.

`.pantheon/check-deploy.py` holds the stack to `docker-compose.yml` (the app's environment entry for
entry, the pinned images, every pairing path, one copy by default behind the router), and CI renders
it with Swarm's own loader, with one copy and with three. No job starts the stack: on Swarm, the
first real run is yours. The same images, the same router and two copies on PostgreSQL are started
and used on [Kubernetes](#kubernetes-and-k3s), and `scripts/deploy-smoke.py` checks a Swarm install
as well as any other.

---

## Kubernetes and k3s

**Shipped** (`B2457`): `deploy/helm/pantheon`, one chart for the app, Chroma, SearXNG, ntfy, the
container workstation and both VM families.

```sh
helm install pantheon deploy/helm/pantheon -n pantheon --create-namespace \
  --set app.env.ALLOWED_ORIGINS=https://pantheon.example.com \
  --set ingress.enabled=true --set ingress.host=pantheon.example.com
```

Every default in `values.yaml` is what `docker-compose.yml` does with nothing set in `.env`, and
`.pantheon/check-deploy.py` keeps them equal. Settings the app reads go under `app.env`; keys and
passwords go in a Secret you name in `app.existingSecret`. The chart makes the pairing tokens once
and keeps them across upgrades. CI lints the chart, renders it with its defaults and with
everything on, and sends both to a real API server with `--dry-run=server`.

CI also installs it, on a throwaway kind cluster with the images built from the same commit, and
uses it (*Clean install boots (Kubernetes)*, `B2752`). Once with one copy: an account with
two-factor sign-in, a saved provider key, an API token, a note and a chat are made, the app's pod is
deleted, `helm upgrade` changes a setting and the workstation's pod is replaced, and everything is
still there. Once with two copies on PostgreSQL behind the router, where a token revoked on one copy
has to stop on the other. The values it uses are in `deploy/helm/pantheon/ci/`, and
`no-kvm-values.yaml` there is a starting point for a laptop. To run the same thing on a throwaway
cluster of your own that has this version's images: `.github/scripts/boot-kubernetes.sh one`, or
`two`.

**Installed the chart before 0.3.0?** The workstation's pod could not start there. After
`helm upgrade`, delete the old one once (`kubectl delete pod pantheon-workstation-0`): Kubernetes
does not replace a StatefulSet's pod that has never become ready.

The workstation pod's gate holds `NET_ADMIN`, so its namespace needs a Pod Security level that
allows it (`privileged`).

### The KVM annotation

**Pods that run VMs (`workstation-vm`, and `android-vm` when it lands) need `/dev/kvm`.** A
container can't open it unless the node's device cgroup allows it, and Kubernetes doesn't let a
pod spec add a device-cgroup rule the way Compose does. Without one of the three options below the
desktops run on TCG and there are no phones. Pick one:

1. **A device plugin (recommended).** It advertises `/dev/kvm` as an extended resource the
   scheduler counts and passes the device in. KubeVirt's `devices.kubevirt.io/kvm` resource is the
   common one; a generic device plugin configured for `/dev/kvm` works too. The pod asks for it:

   ```yaml
   resources:
     limits:
       devices.kubevirt.io/kvm: "1"
   ```

   This is the chart's default, `kvm.mode: devicePlugin`, with the resource name in
   `kvm.resourceName`. If the VM pods stay `Pending`, the cluster has no such plugin.

2. **A privileged pod.** `kvm.mode: privileged`. It works, and it hands the pod every device on
   the node. Only on dedicated nodes, tainted so nothing else lands there (`kvm.tolerations`).
   `kvm.mode: none` runs the VMs on TCG instead, which is slow.

3. **Hand the VMs to KubeVirt.** Each person's desktop and phone becomes a KubeVirt
   `VirtualMachine` instead of a QEMU process in a pod. That needs the
   [direct hypervisor backend](#direct-hypervisor-backend) (**Roadmap**), so it's the long-term
   option, not one that works today.

Only nodes with VT-x or AMD-V should take those pods. Label them yourself, or run Node Feature
Discovery and select on its CPU feature labels, and set `kvm.nodeSelector`, which the workstation pod and both VM families take. If the
nodes are themselves VMs, the [hypervisor host](#hypervisor-hosts) rules apply to each node.

### How the Compose services map

| Compose | The chart |
|---|---|
| `pantheon` | A `StatefulSet`, one replica by default (`app.replicas`; more needs PostgreSQL and `ReadWriteMany` volumes, or the chart refuses), sharing claims for `/app/data` and the projects folder. Readiness and startup probes on `/api/ready`; no liveness probe, for the reason Compose's healthcheck doesn't restart either. |
| *(none)* | With `app.replicas` above one, a `router` `Deployment` (nginx) that the app's `Service` and the ingress point at, keeping each person on one copy |
| `chromadb`, `ntfy` | A `StatefulSet` each with a volume; `ClusterIP` services only |
| `searxng` | A `Deployment`. Its settings are made from the template on every start, with a secret the chart keeps |
| `workstation-net` + `workstation` (+ `debian`, `fedora`, `rocky`) | **One pod.** They share a network namespace in Compose (`network_mode: service:`), which is exactly what containers in a pod do. `NET_ADMIN` on the gate container only; `NET_RAW` dropped from the rest |
| `workstation-vm`, `android-vm` | A `StatefulSet` each on KVM nodes, with the KVM option above, a volume for the VM disks, and `terminationGracePeriodSeconds: 120` so machines shut down cleanly |
| `shm_size` | An `emptyDir` with `medium: Memory` at `/dev/shm` (1Gi for the app, 2Gi for the workstation, 512Mi for the phones) |
| Pairing volumes | One `Secret`. The app mounts each token read-only at Compose's path; each daemon gets a copy in a directory of its own, which it locks down as it does in Compose |
| `ports` bound to `127.0.0.1` | Nothing published but the app, through `ingress` |

The projects folder is shared by the app and every workstation. `ReadWriteOnce` (the default)
works while they share a node; across nodes give `persistence.projects` a `ReadWriteMany` class.

### More than one copy on Kubernetes

**Shipped** (`B2464`). Put `DATABASE_URL` in the Secret `app.existingSecret` names and give both
volumes a `ReadWriteMany` class:

```sh
kubectl -n pantheon create secret generic pantheon-env \
  --from-literal=DATABASE_URL=postgresql://pantheon:secret@db:5432/pantheon
helm upgrade --install pantheon deploy/helm/pantheon -n pantheon \
  --set app.replicas=3 --set app.existingSecret=pantheon-env --set app.env.DATABASE_URL=null \
  --set persistence.data.storageClass=cephfs --set 'persistence.data.accessModes={ReadWriteMany}' \
  --set persistence.projects.storageClass=cephfs --set 'persistence.projects.accessModes={ReadWriteMany}'
```

`app.env.DATABASE_URL=null` drops the chart's SQLite default, so the Secret's value is the one the
app reads; a `postgresql://` URL in `app.env` works too. The chart refuses more than one copy on
SQLite or on `ReadWriteOnce` volumes. Each pod records its own address in the duties lease
(`PANTHEON_REPLICA_ADDRESS`, from the pod's IP), and the router (`router.replicas`, two by default)
lists every pod by its stable name and hashes consistently, so every router sends a person to the
same copy and losing a pod moves only that pod's people. Any ingress controller works: stickiness is
the router's, not the controller's. Set `app.env.FORWARDED_ALLOW_IPS` to the pod network's range.

### k3s specifically

k3s is a fine single-node or small-cluster target. It ships containerd, Traefik as the ingress
(which passes the WebSocket upgrade the live desktop needs), and the `local-path` provisioner,
whose volumes are `ReadWriteOnce` and tied to one node. That's what the app's single replica wants
anyway; pin it to that node. On a single bare-metal k3s node the VMs are one layer deep, same as
Compose.

On a single k3s node, `persistence.*.storageClass` can stay empty (`local-path`) and every pod
lands on the one node. The per-family pools (CPUs, memory, how many run at once) are
`workstationVm.env` and `androidVm.env`, the same names as in Compose.

---

## The licence in a deployment

Pantheon is AGPL-3.0-or-later. Using it costs nothing and needs no permission, at any size. Three
things follow from the licence:

- **Run it unmodified, anywhere, for anyone:** nothing more to do. Every page already links to the
  source.
- **Change the code and let anyone but yourself use it over a network:** AGPL §13 asks you to offer
  those users your modified source. Publish your fork and set `PANTHEON_SOURCE_URL` to it, and the
  Source link on every page points there. See [the Source link](setup.md#the-source-link--and-what-a-modified-copy-owes-its-users).
- **Redistribute it:** keep `LICENSE`, `NOTICE` and `CREDITS.md` with it. Pantheon is a modified
  version of [Odysseus](https://github.com/pewdiepie-archdaemon/odysseus), whose authors keep
  copyright over their parts, and the vendored third-party pieces keep their own licences.
