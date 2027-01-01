<h1 align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/brand/pantheon-lockup-dark.svg"><img src="docs/brand/pantheon-lockup-light.svg" alt="Pantheon" width="360"></picture></h1>

<p align="center"><strong>A self-hosted AI workspace with a computer and an Android phone for your agents.</strong></p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/licence-AGPL--3.0--or--later-blue" alt="AGPL-3.0-or-later"></a>
  <a href="https://github.com/ImPanick/pantheon/actions/workflows/ci.yml?query=branch%3Adev"><img src="https://github.com/ImPanick/pantheon/actions/workflows/ci.yml/badge.svg?branch=dev" alt="Development CI"></a>
</p>

Run local models or connect a provider. Chat, write code, work with documents and automate tasks
in one browser workspace. Watch an agent use its desktop or phone, take control, and hand it back.

[Quick start (dev)](#quick-start)

<table>
<tr>
<td width="50%" valign="top"><a href="docs/media/chat-dark.webp"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/media/chat-dark.webp"><img src="docs/media/chat-light.webp" alt="Pantheon chat showing a user request, tool calls, an approval and the resulting answer" width="100%"></picture></a><br><strong>Chat</strong><br><sub>Talk to your models and follow each tool call.</sub></td>
<td width="50%" valign="top"><a href="docs/screenshots/readme-apollo-dark.webp"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/readme-apollo-dark.webp"><img src="docs/screenshots/readme-apollo-light.webp" alt="Apollo with a Homelab operations Kanban board and fictional work cards" width="100%"></picture></a><br><strong>Apollo’s Kanban</strong><br><sub>Keep work visible as cards move through the board.</sub></td>
</tr>
<tr>
<td width="50%" valign="top"><a href="docs/screenshots/readme-network-dark.webp"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/readme-network-dark.webp"><img src="docs/screenshots/readme-network-light.webp" alt="Network builder with three synthetic servers for an Arr suite, Nextcloud with WebDAV data and Pantheon automation" width="100%"></picture></a><br><strong>Network builder</strong><br><sub>A three-server example: media, private cloud and Pantheon.</sub></td>
<td width="50%" valign="top"><a href="docs/media/workbench-dark.webp"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/media/workbench-dark.webp"><img src="docs/media/workbench-light.webp" alt="Workbench showing reporting steps, a failure branch and a dry-run plan" width="100%"></picture></a><br><strong>Automation Workbench</strong><br><sub>Build workflows, connect failure paths and inspect dry runs.</sub></td>
</tr>
</table>

*Captured from the running app with synthetic chats, cards and infrastructure. Chat uses a
scripted demo model; the server topology is illustrative. Click a panel for the full view.
[Capture details](docs/media/README.md).*

## What you can do

- **Give agents a desktop and a phone.** A persistent Linux workstation and Android emulator,
  streamed beside the chat, with mouse, keyboard, touch and file transfer. Computer use needs a
  capable vision/tool-calling model; Android also needs hardware acceleration.
- **Coordinate work with Apollo.** Organize work as Kanban cards and hand selected tasks to
  Apollo. Keep the board and your conversation together.
- **Build automations visually or in chat.** Schedule tasks, connect success and failure branches,
  inspect a dry run and review a drafted workflow before enabling it.
- **Map your infrastructure.** Draw servers, services and their connections in the Network
  builder, alongside the tools you use to work with them.
- **Choose where inference runs.** Use local endpoints such as Ollama and OpenAI-compatible
  servers, or explicitly connect cloud providers. Configure models and services on your own terms.

[Features](docs/features.md) · [Capabilities and limits](docs/capabilities.md) ·
[More screenshots](docs/media/README.md) · [Measured comparisons](LEDGER.md)

## Quick start

Install Git and Docker with the Compose v2 plugin (`docker compose`).

<!-- which-checkout -->
> These commands use `dev`: 0.3.0 is still in development; the latest release is `v0.2.0`.
> Until images are published for this version, Compose builds from the checkout. Allow extra
> time and disk space for the first build; see the [setup guide](docs/setup.md).
<!-- /which-checkout -->

```bash
git clone --branch dev https://github.com/ImPanick/pantheon.git
cd pantheon
cp .env.example .env
docker compose up -d
```

1. Open [localhost:7000](http://localhost:7000) once the containers are healthy and create the
   admin account. The app binds to `127.0.0.1` by default.
2. Open **Settings → Models & AI → Add Models**, connect a model endpoint and choose a model
   in chat. A model server inside another container or on the host needs an address reachable
   from Pantheon's container; see [setup and troubleshooting](docs/setup.md).
3. Start with a chat or open the Workbench. To enable a full Android guest, follow the
   [Android host guide](docs/android-host.md), including SDK licence acceptance and host setup.

Native Linux/macOS/Windows, GPU setup, HTTPS and updates: [setup guide](docs/setup.md).
For multi-service hosts, Docker Swarm and Kubernetes/Helm: [deployment guide](docs/deployment.md).
VM service layout and platform requirements: [VM services](docs/vm-services.md).

## Documentation and contributing

- [Setup](docs/setup.md) · [Deployment](docs/deployment.md) · [Feature reference](docs/features.md)
- [Roadmap](.pantheon/ROADMAP.md) · [Proof ledger](LEDGER.md) · [Compliance mappings](COMPLIANCE.md)
- [Contributing](CONTRIBUTING.md) · [Agent branch rules](AGENTS.md) · [Report a bug](https://github.com/ImPanick/pantheon/issues)

`dev` is the active development branch; `main` is promoted by the owner. Features and platform
acceptance are still evolving. Read the capability and host guides before relying on a workflow.

## Security

There is always a sign-in. The first run asks for the admin account; registration is
the admin's switch — Settings → Users, off on a new install.
An older install using (`AUTH_ENABLED=false`, or `LOCALHOST_BYPASS=true`) asks for one now: those variables are ignored.
Read the [upgrade notes](CHANGELOG.md#changed--read-this-before-upgrading) before updating.

Keep model and service ports private; configure HTTPS before remote access.
See [security configuration](docs/setup.md#security-notes) and
[SECURITY.md](SECURITY.md) for reporting a vulnerability privately.

## Licence and credits

**AGPL-3.0-or-later** — free and open source. See [LICENSE](LICENSE) and the
`SPDX-License-Identifier: AGPL-3.0-or-later` notices in program files.
Pantheon will stay free and open source, forever. This is project intent, not an additional
licence restriction; see [the licence in a deployment](docs/deployment.md#the-licence-in-a-deployment).

Pantheon was founded and architected by Joseph Jeffrey ([ImPanick](https://github.com/ImPanick)).
It is a modified version of [Odysseus](https://github.com/pewdiepie-archdaemon/odysseus), whose own
code also referenced `odysseus-dev/odysseus`. The fork point, `b4d1293`, was committed upstream on
20 August 2026; the fork itself began on 24 August 2026 (UTC).
Pantheon is not affiliated with or endorsed by the Odysseus project. Modification notices are in
[NOTICE](NOTICE); third-party licences and contributors are in [CREDITS.md](CREDITS.md).
The [project history](docs/history.md) describes the fork and its origins.

<details>
<summary>Development evidence and tracked status</summary>

<p>
  <a href="https://github.com/ImPanick/pantheon/actions/workflows/secret-scan.yml?query=branch%3Adev"><img src="https://github.com/ImPanick/pantheon/actions/workflows/secret-scan.yml/badge.svg?branch=dev" alt="Secret scan on dev"></a>
  <a href="https://github.com/ImPanick/pantheon/actions/workflows/workflow-security.yml?query=branch%3Adev"><img src="https://github.com/ImPanick/pantheon/actions/workflows/workflow-security.yml/badge.svg?branch=dev" alt="Workflow security on dev"></a>
  <a href="https://github.com/ImPanick/pantheon/actions/workflows/dependency-review.yml?query=branch%3Adev"><img src="https://github.com/ImPanick/pantheon/actions/workflows/dependency-review.yml/badge.svg?branch=dev" alt="Dependency review on dev"></a>
  <a href="https://github.com/ImPanick/pantheon/actions/workflows/container-scan.yml?query=branch%3Adev"><img src="https://github.com/ImPanick/pantheon/actions/workflows/container-scan.yml/badge.svg?branch=dev" alt="Container scan on dev"></a>
</p>

Changes are tracked in the [roadmap](.pantheon/ROADMAP.md), with verifiable claims in the
[ledger](LEDGER.md). Thirty-one checkers run in CI; the figures below are checked against their sources.

**2712 tracked tasks, 2433 done.** Over the last ten waves, done went **90.0% → 89.7%**
and open went **270 → 279**: 11 rows filed against 2 closed, a file-to-close
ratio of **5.500**. Of the last 40 rows filed (`B3101`–`B3324`), **none** is on the
[ship line](.pantheon/SHIP-LINE.md). This does not replace release validation.

Historical suite measurement: **20,309 passing**, 2026-10-18 at `c66fe54`, not a live count.

![Dated test measurement: 20,309 passing on 2026-10-18](https://img.shields.io/badge/tests-20%2C309%20passing%20on%202026--10--18-lightgrey)

</details>
