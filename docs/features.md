# Everything in Pantheon

The README covers the headline features. This is the full list, and what the fork added over [Odysseus](https://github.com/pewdiepie-archdaemon/odysseus).
How each one is controlled, and by whom, is in the [capabilities reference](capabilities.md); running it on a server is the [deployment guide](deployment.md).

## Agents and models
- Local or API models: OpenAI-compatible servers (LM Studio, Ollama, vLLM, llama.cpp) and the frontier
  providers, with OpenAI's pro, deep-research and codex models routed to the Responses API they need
- Model serving on this machine or a remote host over SSH, with hardware-aware recommendations and
  downloads
- Tool execution, MCP servers (and a builder that makes one in your workstation and tries it before an
  admin registers it), shell, filesystem, skills and memory, behind per-person approval rules
- Skills learned from finished chats, used again on their own above a confidence bar you set
  (85% by default), and written, edited or published from chat when you ask; a stuck model can ask a
  stronger one and keep the answer as a skill
- Automations from a sentence in chat: a scheduled or event-driven task, or a multi-step workflow
  drafted switched off for you to check in the Workbench, where steps are wired by dragging from a
  port; a failed step comes back with the model's explanation and a fix you can apply
- Tool approvals on your lock screen, by Web Push, with Pantheon closed
- Models by API key, or by signing in with a ChatGPT or GitHub Copilot subscription
- Plan mode that asks what you have in mind before it drafts; reasoning effort from Low to Max, and
  `ultrathink` for one turn at Max
- Chat compaction that brings a long conversation to about a tenth of the window from a dense summary
  plus the newest messages word for word
- Emoji reactions both ways — the model can react to your message, and hears yours on its next turn
- A vault of your own for keys and logins the agent may use, within the rules you set (a git host's
  token signs in `git` and `gh` in the agent's shell)

### When an Apollo reply stops

If Apollo stops a repeating response, open **Download run log** on that reply to check
which steps reached the tools. The log contains stages, counts and timings. It omits chat
text and tool arguments. If a correction says **Delivery unconfirmed**, choose **Review**
in the queue before sending it again.

These examples use a scripted model and sample data.

![Desktop view of the stopped reply with its own Download run log button](screenshots/apollo-correction-desktop.png)

<img src="screenshots/apollo-correction-mobile.png" alt="Phone view showing a held correction and its Review button above the composer" width="390">

### Return to a goal or revise its result

Open **Apollo** and select a goal. **Run history** shows the lead’s ten most recent
attempts, newest first. Use the short run ID and start time to tell similar attempts
apart. **Run finished** describes one attempt. Check **Outcome** for the result of
the whole goal. If the list fails to load, **Retry history** reads it again without
starting more work.

On a stopped goal, **Run again** starts another attempt on the same goal.
On a completed goal with its original lead, choose **Request a revision**, describe
the change and select **Start revision**. The lead keeps the goal’s model settings
and remaining budget. If the result changes while you type, review it and reopen
the form to confirm your draft. Escape returns focus to the button.

These examples use a scripted local model and a sample log.

![Apollo goal with the lead’s earlier results, tool step counts and run IDs](screenshots/apollo-goal-runs-desktop.png)

<img src="screenshots/apollo-goal-runs-mobile.png" alt="Run history on a phone with separate entries for each attempt on the same goal" width="390">

## How well memory search works

The [test set](../.pantheon/fixtures/retrieval_probe.json) contains 20 fictional memories.
For the 30 questions those memories can answer, both systems found a relevant memory in
their first five results equally often. Pantheon sent fewer unrelated memories to the model.
The test uses the same embedding model for both systems and scores eight questions with
no matching memory separately. Results on your own conversations may differ.

| Retrieval test set | MRR | recall@5 | Share of returned memories that were relevant |
|---|---|---|---|
| Odysseus, as it installs | 0.933 | 0.93 | 62% |
| Pantheon, as it installs | 0.917 | 0.93 | 80% |

Mean reciprocal rank (MRR) measures how early the first relevant memory appears.
With its vector service offline, Odysseus scored 0.633 MRR and 0.63 recall@5.
Pantheon runs the embedding model in the app. The [ledger](../LEDGER.md#memory-and-retrieval)
explains how to reproduce the comparison and where each system missed.

## Computer use
- The workstation: desktop, live stream with take-over, a saved starting point and Reset, per-person
  homes and projects folders, sudo by default, networks declared per person
- The agent's own live Firefox on a separate screen, with its own tabs and address bar
- Screen grounding with numbered marks; *Computer Use* mode, accepted once behind a warning, so steps
  inside your own workstation run without a card — a command that deletes or overwrites still asks
- *Use the VM*: a job asked for in the VM, in a chat, a goal, a hand-off or a schedule, is done on its screen and
  not in a shell, and the screen comes up beside the chat so you can watch
- A power switch for your own VM: agents turn it on when a job needs it, restart it and turn it off, and you are
  told each time; the VM window has the same switch
- Devices: Android phones, foldables and tablets on Google's emulator, or a mobile view without hardware acceleration

## Workspace
- Deep research with source reading and reports; Compare for blind side-by-side model tests
- Documents: a writing-first editor with AI edits and suggestions, Markdown, HTML and CSV, nested
  folders, PDF and Word export
- Email over IMAP/SMTP with triage, tags, summaries, reminders and reply drafts; a workflow can start
  when mail arrives
- Notes, tasks and a calendar with CalDAV sync; gallery and image editor
- The cockpit: one window with a tuckable workspace column (Document, Workstation, Browser) in four
  layouts, twenty-two palettes in two finishes, a command palette, and the same app at phone width
- An untouched New Chat has original ASCII scenery behind its welcome (a trireme on the Aegean, a
  faint Olympus ridge and a temple), with gentle motion that stops when the tab is hidden and a still
  scene for reduced motion: [Notebook](review/voyage-notebook-1440.png),
  [Channel](review/voyage-channel-1440.png), [Mintchat at phone width](review/voyage-mintchat-390.png).
  Every palette at a glance: [desktop](review/palette-picker-1400.png),
  [phone](review/palette-picker-390.png). These five are earlier captures, before the cockpit's material.
- Boards: a Kanban that Apollo and the agents work, with each board run your way. Flow moves cards when
  they are ready; Agile fills short sprints from a backlog; Waterfall opens one phase after another.
  Epics hold stories, a plan and a calendar show what falls when, and Apollo breaks a goal into stories
  for your yes. Each word says what it means where you meet it
- Say it to whoever is in front of you: a message typed to an agent that was for Apollo is passed on to
  Apollo, says so, and can be taken back ([how it is told apart](apollo-passback.md))

## Code

The Design tab keeps the shared file's live status and revision controls while
the palette or properties has focus.

![Design beside its shared source with live status, Undo mine and Save](screenshots/design-shared-context-desktop.png)

- The Code window: a CodeMirror 6 editor on a project in your workstation, with its terminal,
  language servers, Git, Run and Debug, and Testing
- The agent beside it, in Plan or Build, with a checkpoint before each message so any message can be
  undone, and a review pane of what it changed
- Sub-tasks the agent hands to child sessions, and outside agents (OpenCode, Claude Agent, Codex,
  Goose, Gemini CLI, OpenHands) on Pantheon's own approval card ([`acp.md`](acp.md))
- A reviewer reads every change before it counts as done, and sends "changes" back to the agent
- Try the app: the project's dev server opens in the workstation's browser for the agent to check,
  and an Android build installs on your phone for the agent to tap through

The conversation and shared-file discussion stay beside the editor on a wide screen.
This example project shows two views working in the same file:

![Code editor beside the conversation and shared-file discussion](screenshots/code-idle-desktop.png)

On a phone, use the chat control to switch between the file and the conversation:

![The same shared file in Code on a phone](screenshots/code-idle-mobile.png)

Choosing another Code file keeps that file's address even when an earlier Save finishes.
The same project can remain open in split editors, with React rendered beside its source:

![React source and preview after opening a file during Save](screenshots/code-save-navigation-desktop.png)

![The same React file and preview on a phone](screenshots/code-save-navigation-mobile.png)

## Voice
- Voice chat like a call, dictation that says *Listening . . .* and *Transcribing . . .*, and a
  per-person *Conversation* switch that reads every reply aloud — Kokoro, Chatterbox or Piper, Whisper
  for speech-to-text, all on your own hardware

## Running it
- One `docker compose up`; sign-in always on, accounts with display names, 2FA, and an
  admin switch for open sign-up
- Nothing phones home: the workstation's Firefox is locked down by policy, and the screenshot pipeline
  itself fails if a page tries to reach another host

## What the fork added

Pantheon forked [Odysseus](https://github.com/pewdiepie-archdaemon/odysseus) — the fork began on 24 August 2026 — and has
been built on every day since. Everything below arrived after the fork; each has its row in
[`.pantheon/ROADMAP.md`](../.pantheon/ROADMAP.md), where how it was verified is written down.

| | Added since the fork |
|---|---|
| **Interface** | The cockpit: a new shell with a docked workspace column, twenty-two palettes in a hairline or glass finish, the composer deck, `/` and `@` pickers, a next step waiting for <kbd>Tab</kbd> |
| **Computer use** | The workstation (container or KVM VM), KasmVNC live desktop with take-over, the agent's own live browser, four OS images, screen grounding, Computer Use mode, saved starting points |
| **Devices** | Android phones, foldables and tablets the agent drives, installed on demand |
| **Agents** | The Agents hall — 259 agents, 18 teams, evaluation cases through the real harness, model-capability checks |
| **Automations** | The Workbench: canvas, branches, If/Switch, dry runs, *Describe it*, versions you can undo, workflows as files you can hand someone without their keys |
| **Voice** | Voice chat, local speech-to-text, Kokoro/Chatterbox/Piper replies, the Conversation switch |
| **Local models** | The slim tool set and `find_tools`, nine more tool-call formats read, reasoning effort, context windows read from LM Studio and Ollama, compaction that works on a slow model |
| **Memory** | The Brain rebuilt around a local embedding model that needs no service and ships in the image |
| **Trust** | Mailbox and service sign-in reduced to one record type, an agent that reaches its host only behind a denylist it cannot edit, every outbound call paced, a checker in CI for each way a fact here has been caught rotting |

The numbers behind each — and the command that reproduces them — are in the [proof ledger](../LEDGER.md).
