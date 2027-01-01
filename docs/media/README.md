# Screenshots and animations

Every picture in this folder is made by one command, from this checkout, against a
fictional world — nothing here was taken by hand, so nothing here goes stale on purpose:

```bash
sh workstation/provision.sh client /tmp/kasmvnc-client     # once: the live-desktop client
python3 scripts/showcase/capture.py --workstation --desktop-client /tmp/kasmvnc-client/www
```

Run it before a release. It takes about six minutes and needs Python with
[Playwright](https://playwright.dev/python/) (`pip install playwright` then
`playwright install chromium`), Pillow and httpx, `ffmpeg` on the `PATH`, and Docker for
`--workstation`. If the interpreter you run it with does not have Pantheon's own
requirements, pass the one that does: `--server-python .venv/bin/python`.

| Option | |
|---|---|
| `--workstation` | also start a `pantheon-workstation` container and photograph the agent's desktop, the Devices room and the desktop GIF. Without it those are left as they are. |
| `--workstation-image` | the image to use (default: the newest `pantheon-workstation:*`) |
| `--desktop-client DIR` | KasmVNC's unpacked web client, so the desktop is drawn live as in the Docker image rather than as pictures |
| `--only chat,workbench` | just those scenes; `--list` prints them all |
| `--no-gifs` | screenshots only |
| `--force` | rewrite every file, even one that did not visibly change |
| `--keep-data` | keep the throwaway data directory to look around in |

## What it does

1. Starts `app.py` on a throwaway data directory and a free loopback port, with
   authentication on. It inherits nothing that points at real data: the database is
   the throwaway one, and every address, key and token `.env.example` names is blank —
   so neither your shell nor your `.env` can put the demo into your real install, or
   your real models into a picture.
2. Seeds a fictional world **through the API** — documents in nested folders, a chain
   of automations with a failure branch and a dry run, a workflow (two steps, one start),
   skills with an imported package and a group, notes, a week of calendar, memories. The
   skill package is the one exception: importing fetches from GitHub, so the importer's
   own `install_package` is handed the package instead, before the server starts.
3. Plays the chats on a **scripted stand-in model** (`scripts/showcase/demo_model.py`,
   shown as `scripted-demo`): its words are written down, and Pantheon runs every tool
   call for real against the demo data — the approval cards are real, and so are the
   folders the agent files into and the event it books. The Workbench's own requests to a
   model (*Describe it*'s draft) are answered from the same script, as plain JSON.
4. Drives Chromium through each scene, in the `dark` and `light` palettes at 1440×900
   and three at phone width, and records the GIFs. Chromium is given a proxy address
   that answers nothing, with loopback the only exception, and any page request to
   another host fails the run.
5. Writes screenshots as WebP at quality 90 — the cockpit's grain is what lossless
   formats cannot compress (`media.py` has the measurement) — and two-pass palette
   GIFs at 900 px and 12 fps, then stops everything it started. While a GIF records,
   the cockpit's slow background drift is held still, or every frame is stored whole.

**Churn.** A picture whose pixels moved by less than 0.4% — a clock, "5m ago" — is left
as committed, and so is a GIF with as many frames that opens and closes on the same
picture, so a release-day run changes only what really changed. The live agent turn
waits on the product, so `agent.gif` and `desktop.gif` are rewritten every run. The
budgets (400 KB a screenshot, 3 MB a GIF, 15 MB in all) are in `scripts/showcase/media.py`, and
`tests/test_the_showcase_pipeline.py` holds the README to them.

## What each file shows

Desktop showcase scenes have `-dark.webp` and `-light.webp` variants. The front page
uses a small selection; the gallery below keeps the wider tour.

| File | Shows |
|---|---|
| `workstation-*` | the agent's Ubuntu desktop live in the workspace column beside its chat: it wrote a page, checked it in a shell, opened a terminal and started a server |
| `chat-*` | an agent turn — each tool call, the approval card it raised, the answer |
| `agents-*` | the Agents hall: teams, departments, the agents to summon |
| `devices-*` | the Workbench's Devices room: the phones and tablets, one drawn with its keys |
| `workbench-*` | the Workbench canvas after *Show me what this would do* on a chain with a failure branch, the shelf of workflows beside it |
| `tasks-*` | the Tasks window |
| `documents-*` | the Library's documents, in folders |
| `skills-*` | the Skills window: the person's own, an imported package, a group |
| `settings-*` | Settings → Workstation |
| `palette-*` | the command palette (Ctrl+K) |
| `themes-*` | the twenty-two palettes |
| `brain-*` | the Brain's memories |
| `phone-chat`, `phone-documents`, `phone-tasks` | the same at 390×844 (`.webp`) |
| `describe.gif` | *Describe it*: the bank-mail example drafted into three steps marked *check me*, *Check them now*, *All look right*, switched on. The scene registers `scripts/showcase/demo_chat.py` — a chat server that writes posts to a file — through the admin route, and removes it and the workflow after |
| `agent.gif` | a turn live: thinking, the approval card, the tool calls, the answer |
| `desktop.gif` | the workstation turn live, its desktop docked beside the chat: the terminal opened, the command typed, the server started |
| `composer.gif` | the message box: `/` for skills and commands, `@` for agents to summon |
| `workflow.gif` | wiring *if it fails* by dragging, then a dry run of the chain |
| `filing.gif` | dragging documents into folders |
| `palette.gif` | Ctrl+K: what *work* finds, then *skills* and Enter |
| `themes.gif` | switching palettes |

Every name, file and figure in the pictures is invented; the e-mail addresses are at
`example.com`.


## Current README captures

The front-page grid has four panels, in order: Chat, Apollo’s Kanban, Network builder
and Automation Workbench. Each has a light and dark variant. All are authenticated
Chromium captures made from `eeb1fcb1` with synthetic data. Chat, Network and Workbench use 1440×900; Kanban uses
1920×1200 so all six columns fit, in its built-in full-page view. All panels keep
the same 8:5 aspect ratio. No UI markup or styles were edited for a screenshot.

Chat and Workbench use the existing capture scenes and scripted demo model. Tool
calls and the Workbench dry-run renderer are real. Apollo’s board contains nine
fictional operations cards, seeded and moved through the normal board API; the
states illustrate the UI, not completed work by an AI model. The empty workspace
and global sidebar are tucked using their normal controls where more room helps.

The Network example has exactly three synthetic servers: a media server running an
illustrative *Arr suite, a private-cloud server with Nextcloud and a WebDAV data
endpoint, and a server for Pantheon automation. Nested services and links are saved
through the real infrastructure API. Addresses use documentation IPs and reserved
example domains. Nothing is installed, connected, probed or deployed to those hosts.

The extra API seed and capture receipt is retained with the private review kit;
the application itself is unchanged. Full-resolution variants:
[Apollo dark](../screenshots/readme-apollo-dark.webp),
[Apollo light](../screenshots/readme-apollo-light.webp),
[Network dark](../screenshots/readme-network-dark.webp),
[Network light](../screenshots/readme-network-light.webp).

The earlier [Code dark](../screenshots/readme-code-dark.webp) and
[Code light](../screenshots/readme-code-light.webp) captures remain available as
part of the wider tour. They use the real app and shipped workstation filesystem
daemon with a disposable project from the existing
[`test_the_code_page_in_a_browser.py`](../../tests/test_the_code_page_in_a_browser.py)
fixture. They do not demonstrate a desktop VM, live model or collaboration task.

The SVG wordmark comes from [Pantheon’s existing mark](../brand/README.md), unchanged.
Its two variants support light and dark backgrounds without external fonts.

## Extended gallery

These existing showcase captures use the fictional world and scripted model described
above. They are retained as a broader tour; they were not all regenerated with the
two current README scenes. Hardware-dependent scenes need their documented host.

<table>
<tr>
<td width="50%" valign="top"><picture><source media="(prefers-color-scheme: dark)" srcset="workstation-dark.webp"><img src="workstation-light.webp" alt="Pantheon's cockpit: the agent's chat on the left, where it wrote a web page, listed it in a shell, opened a terminal and started a web server, and on the right the live screen of the Ubuntu desktop it did that in, with Take over and Reset beside it" width="100%"></picture><br><sub><b>The desktop.</b> The agent wrote a page, checked it in a shell and started a server in a terminal, in a Linux desktop of its own, while you watch.</sub></td>
<td width="50%" valign="top"><picture><source media="(prefers-color-scheme: dark)" srcset="workbench-dark.webp"><img src="workbench-light.webp" alt="The Workbench: on the left a shelf with Tasks and chains and a workflow; on the canvas a chain of steps with a dashed failure branch, each step saying what a run would do" width="100%"></picture><br><sub><b>The Workbench.</b> Automations as a graph of steps, with a failure branch and a dry run that runs nothing.</sub></td>
</tr>
</table>

<table>
<tr><td colspan="2"><img src="desktop.gif" alt="Animation: a question typed into a new chat asks the agent to build a page and serve it from a terminal; while the trace streams, the docked live desktop beside it opens a terminal, the command is typed into it and the web server starts" width="100%"><br><sub><b>The agent in its desktop.</b> Chat on the left, its live screen on the right, every keystroke as it happens.</sub></td></tr>
<tr><td colspan="2"><img src="describe.gif" alt="Animation: in the Workbench, New workflow, the example sentence when mail arrives from my bank, summarise it and post it to my chat server is drafted into three steps marked Drafted, check me, switched off; Check them now lists what each step would do, All look right checks them, and Switch on turns the workflow On" width="100%"><br><sub><b>Describe it.</b> One sentence in, three steps out, switched off until you've read what each one would do.</sub></td></tr>
<tr>
<td width="50%" valign="top"><picture><source media="(prefers-color-scheme: dark)" srcset="agents-dark.webp"><img src="agents-light.webp" alt="The Agents window: teams such as Chief of Staff, Code Health, Content Studio, Creator Room, CRM Desk and Engineering Desk above a search over 259 agents in sections from Email and Inbox to Finance and Operations" width="100%"></picture><br><sub><b>The agents.</b> 259 of them in 26 sections and 18 teams.</sub></td>
<td width="50%" valign="top"><picture><source media="(prefers-color-scheme: dark)" srcset="chat-dark.webp"><img src="chat-light.webp" alt="A chat where the agent listed the scheduled tasks, read the launch checklist, checked the calendar and booked a slot, each step listed above its answer" width="100%"></picture><br><sub><b>A turn you can follow.</b> Every tool call, the one you approved, and the answer.</sub></td>
</tr>
<tr>
<td width="50%" valign="top"><picture><source media="(prefers-color-scheme: dark)" srcset="devices-dark.webp"><img src="devices-light.webp" alt="The Workbench's Devices room: a list of Google Pixel phones and foldables, each drawn in its colour, beside a Pixel 9 Pro drawn with its side keys and a Turn on button" width="100%"></picture><br><sub><b>Devices.</b> Pick a phone, foldable or tablet and it's installed and turned on for you and your agents.</sub></td>
<td width="50%" valign="top"><picture><source media="(prefers-color-scheme: dark)" srcset="settings-dark.webp"><img src="settings-light.webp" alt="Settings open on the Workstation panel, saying the workstation is answering, with its address, token, kind of machine and the sudo switch" width="100%"></picture><br><sub><b>Workstation settings.</b> Who can use it, its network, sudo, and what each choice can't undo.</sub></td>
</tr>
</table>

<table>
<tr><td colspan="2"><img src="agent.gif" alt="Animation: a question typed into a new chat, the agent's thinking streaming in, an approval card answered with Allow for this task, two tool calls completing and an answer with a table" width="100%"><br><sub><b>An agent turn, live.</b> Thinking as it streams, the card asking before it reads your files, each tool call, the answer.</sub></td></tr>
<tr><td colspan="2"><img src="workflow.gif" alt="Animation: on the Workbench canvas a dashed arrow is dragged from a step's if-it-fails port to another step, the step is opened and Show me what this would do lays a plan across the chain" width="100%"><br><sub><b>Wiring a workflow.</b> Drag a step's failure port onto the step that should run next, then ask what the chain would do.</sub></td></tr>
<tr><td colspan="2"><img src="composer.gif" alt="Animation: typing a slash in the message box opens the skills and commands, typing res narrows them; then typing an at sign opens Summon an agent with the hall's agents, and re narrows them" width="100%"><br><sub><b>The message box.</b> <kbd>/</kbd> for skills and commands, <kbd>@</kbd> for agents.</sub></td></tr>
<tr>
<td width="50%" valign="top"><img src="palette.gif" alt="Animation: Ctrl+K opens the command palette; typing work offers the Workstation, the Workbench, settings and a chat, and skills then Enter opens the Skills window" width="100%"><br><sub><b>Command palette.</b> <kbd>Ctrl</kbd>+<kbd>K</kbd>, type, Enter.</sub></td>
<td width="50%" valign="top"><img src="filing.gif" alt="Animation: two documents are dragged from the list onto the Finance and Personal folder chips, and each folder's count goes up" width="100%"><br><sub><b>Filing.</b> Drag a document onto a folder.</sub></td>
</tr>
<tr>
<td width="50%" valign="top"><picture><source media="(prefers-color-scheme: dark)" srcset="skills-dark.webp"><img src="skills-light.webp" alt="The Skills window with the person's own skills, an imported package split into Writing and Research sections, and a group called Launch week" width="100%"></picture><br><sub><b>Skills.</b> Your own, packages imported from skills.sh or GitHub, and groups you switch as one.</sub></td>
<td width="50%" valign="top"><picture><source media="(prefers-color-scheme: dark)" srcset="tasks-dark.webp"><img src="tasks-light.webp" alt="The Tasks window listing scheduled tasks with their schedules, retry counts and a Part of a workflow chip on each" width="100%"></picture><br><sub><b>Tasks.</b> Scheduled prompts and actions with retries, time zones and time limits.</sub></td>
</tr>
<tr>
<td width="50%" valign="top"><picture><source media="(prefers-color-scheme: dark)" srcset="documents-dark.webp"><img src="documents-light.webp" alt="The Library's documents tab with folder chips for Unfiled, Clients, Finance, Personal and Projects, and documents listed with their folder paths" width="100%"></picture><br><sub><b>Documents.</b> Nested folders, filed by you or by the agent.</sub></td>
<td width="50%" valign="top"><picture><source media="(prefers-color-scheme: dark)" srcset="brain-dark.webp"><img src="brain-light.webp" alt="The Brain window listing memories tagged preference, project, contact, fact and identity" width="100%"></picture><br><sub><b>Brain.</b> What the assistant remembers, where each memory came from, and how often it's used.</sub></td>
</tr>
<tr>
<td width="50%" valign="top"><picture><source media="(prefers-color-scheme: dark)" srcset="palette-dark.webp"><img src="palette-light.webp" alt="The command palette after typing work, offering the Workstation screen, the Workbench, settings pages, a slash command and a matching chat" width="100%"></picture><br><sub><b>One box for everything.</b> Windows, settings, commands and chats.</sub></td>
<td width="50%" valign="top"><picture><source media="(prefers-color-scheme: dark)" srcset="themes-dark.webp"><img src="themes-light.webp" alt="The Theme window with palette swatches over a chat" width="100%"></picture><br><sub><b>Themes.</b> Twenty-two palettes, light and dark.</sub></td>
</tr>
<tr><td colspan="2"><img src="themes.gif" alt="Animation: the Theme window switching through the light, paper, forest, ocean, copper and lavender palettes and back to dark" width="100%"><br><sub><b>Switching palettes.</b> One click each.</sub></td></tr>
<tr><td colspan="2" align="center"><img src="phone-chat.webp" alt="The launch-week chat at phone width" width="31%"> <img src="phone-documents.webp" alt="The Library at phone width" width="31%"> <img src="phone-tasks.webp" alt="The Tasks window at phone width" width="31%"><br><sub><b>At phone width.</b> The same app in one hand.</sub></td></tr>
</table>
