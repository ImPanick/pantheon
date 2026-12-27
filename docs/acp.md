# Pantheon in your editor (ACP)

Zed and the JetBrains IDEs can use an outside agent in their agent panel
through the [Agent Client Protocol](https://agentclientprotocol.com) (ACP).
`scripts/acp/pantheon_acp.py` is that agent for Pantheon: the editor starts
it, and it turns the panel into a Pantheon chat, with your models, Pantheon's
tools and approvals, and your workstation. It is one Python file with no
dependencies (Python 3.10 or newer); copy it anywhere.

It does not read or write files on your computer, and it does not use the
editor's own file or terminal access. Pantheon's tools run in your Pantheon
workstation, so the folder open in your editor is only a name to Pantheon
unless you tell the bridge which workstation folder matches it (below).

## 1. Make an API token

API tokens are made by an admin. In Pantheon open **Settings → Integrations →
Open MCP & Integrations** (the Workbench's MCP & Integrations room), press
**Add Integration** and choose **API token**. Give it a name (for example
"Zed"), leave **chat** ticked under *It may*, and press **Create**. Copy the
`pan_…` token now: it is not shown again.

Anyone holding the token can chat as you. Revoke it from the same list when
you stop using it.

## 2. Settings the bridge reads

| Setting | What it is |
| --- | --- |
| `PANTHEON_TOKEN` | The token. Environment only, never a flag. |
| `PANTHEON_TOKEN_FILE` | Or: a file holding the token, so it is not in the editor's settings. |
| `PANTHEON_URL` / `--url` | Your Pantheon, `https://…`. Plain `http://` only to `localhost`. |
| `PANTHEON_WORKSPACE` / `--workspace` | The folder **in your workstation** that matches the editor's project. Without it Pantheon's tools start in your workstation's home, and the first reply says so. |
| `PANTHEON_MODEL` / `--model` | The model for new chats, as Pantheon's model menu names it (or `endpoint-id|model`). Without it, the first model Pantheon lists. |
| `PANTHEON_TIMEOUT` | Seconds of silence from Pantheon before a turn ends with an error (default 300). |

TLS is always checked. If your Pantheon uses a private CA, point
`SSL_CERT_FILE` at its certificate bundle.

## 3. Zed

Open the Agent settings (`agent: open settings`), go to **External Agents**,
press **Add Agent → Add Custom Agent**, and fill in the entry Zed opens in
`settings.json`:

```json
{
  "agent_servers": {
    "Pantheon": {
      "type": "custom",
      "command": "python3",
      "args": [
        "/home/you/tools/pantheon_acp.py",
        "--url", "https://pantheon.example.com",
        "--workspace", "/home/you/projects/app"
      ],
      "env": { "PANTHEON_TOKEN_FILE": "/home/you/.config/pantheon/token" }
    }
  }
}
```

On Windows, use `py` (or the full path to `python.exe`) and escape the
backslashes in JSON:

```json
{
  "agent_servers": {
    "Pantheon": {
      "type": "custom",
      "command": "py",
      "args": [
        "C:\\Users\\you\\tools\\pantheon_acp.py",
        "--url", "https://pantheon.example.com",
        "--workspace", "/home/you/projects/app"
      ],
      "env": { "PANTHEON_TOKEN_FILE": "C:\\Users\\you\\.pantheon-token" }
    }
  }
}
```

`--workspace` is a path in your **workstation**, so it keeps the
workstation's form even when the editor runs on Windows. If something goes
wrong, `dev: open acp logs` in Zed's command palette shows every message.

## 4. JetBrains IDEs

In the **AI Chat** tool window, open the **⋯** menu and choose **Add Custom
Agent**. The IDE opens `~/.jetbrains/acp.json`; add Pantheon under
`agent_servers` (the key is the name the chat shows):

```json
{
  "agent_servers": {
    "Pantheon": {
      "command": "/usr/bin/python3",
      "args": [
        "/home/you/tools/pantheon_acp.py",
        "--url", "https://pantheon.example.com",
        "--workspace", "/home/you/projects/app"
      ],
      "env": { "PANTHEON_TOKEN_FILE": "/home/you/.config/pantheon/token" }
    }
  }
}
```

JetBrains asks for the full path to the command. On Windows that is your
`python.exe`, written with escaped backslashes as in the Zed example. ACP
agents do not run under WSL in JetBrains IDEs. If Pantheon does not appear,
check the JSON and restart the IDE.

## 5. Keeping the token out of the settings file

Either form above works. You can also put the token in `env` as
`"PANTHEON_TOKEN": "pan_…"`, but then it sits in plain text in the editor's
settings. A token file readable only by you is better. In PowerShell:

```powershell
Set-Content -Path "$HOME\.pantheon-token" -Value "pan_your_token_here" -NoNewline
icacls "$HOME\.pantheon-token" /inheritance:r /grant:r "$($env:USERNAME):(R,W)"
```

On Linux or macOS:

```sh
mkdir -p ~/.config/pantheon && umask 077 && printf '%s' 'pan_your_token_here' > ~/.config/pantheon/token
```

To check the bridge by hand before you set up the editor (PowerShell):

```powershell
$env:PANTHEON_TOKEN_FILE = "$HOME\.pantheon-token"
'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":1}}' |
  py C:\Users\you\tools\pantheon_acp.py --url https://pantheon.example.com
```

It answers one line of JSON. Errors and notes go to stderr; the token never
appears in either.

## 6. Headless runs, for CI

The same file runs one message without an editor, the way `opencode run`
does, for a CI job or a script:

```
PANTHEON_TOKEN=pan_... python3 pantheon_acp.py run --url https://pantheon.example \
  --workspace /home/you/projects/app "Summarise what changed in the last commit"
```

The message can also come on stdin (`-`, or no message at all). The answer
goes to stdout as it streams; each step Pantheon takes goes to stderr. With
`--json`, stdout carries one JSON object per line (each ACP update) and ends
with `{"type": "result", "stopReason": ..., "exit": ..., "chat": ...}`.
`--title` names the chat in Pantheon (default *CI run*).

| Exit | Meaning |
| --- | --- |
| 0 | The agent finished. |
| 1 | Pantheon or the model reported an error (its words are on stderr). |
| 2 | Nothing was sent: no token, no address, or no message. |
| 3 | A step needed a person's yes. Nobody is there to give it, so the run was stopped and the step printed; the chat stays in Pantheon to answer and carry on. |
| 4 | The run stopped short (out of rounds or budget). |

A headless run never answers an approval, not even with *Deny*.

## What you get, and what you don't yet

- Each panel thread is a Pantheon chat (it shows in your chat list), and the
  editor can reopen it: the bridge replays its messages.
- Replies, reasoning, each tool Pantheon runs, and Pantheon's plan or to-do
  list show in the panel. A tool's file shows at the editor's own path when
  `--workspace` maps it.
- When Pantheon wants an approval, the editor asks you with the same choices
  Pantheon's card gives (*Allow for this task*, *Allow for this chat*,
  *Deny*). Dismissing the question is a *Deny*.
- Stop in the editor stops the run in Pantheon.
- Images and audio are not sent; text and the text of attached files are.
  MCP servers configured in the editor are not used: Pantheon uses its own.

Two of Pantheon's safety rules apply to every API token, and so to this
bridge, as Pantheon stands today:

- **An API token cannot answer an approval.** Pantheon answers *"Tool
  approvals require an interactive session. API tokens cannot authorize a
  gated action."* and the panel shows that sentence. The card itself stays
  open in that chat in Pantheon until it expires (ten minutes) or the chat's
  next message replaces it.
- **A token's chat does not get the shell or the file tools** (`bash`,
  `python`, `read_file`, `write_file`, `edit_file`, `apply_patch`, `grep`,
  `glob`, `ls` and a few others), the same cap a non-admin account has.

So today the editor panel is a Pantheon chat with Pantheon's other tools, not
yet a coding agent that edits your project.

## Outside agents in the Code window

The other direction: the Code window can run another coding agent in your
workstation, in the open project, over the same protocol. Pick it in the Code
chat's agent menu under **In your workstation**:

| Agent | Command it runs | Add it in the terminal |
| --- | --- | --- |
| OpenCode | `opencode acp` | `curl -fsSL https://opencode.ai/install \| bash` |
| Claude Agent | `claude-agent-acp` | `npm install -g @agentclientprotocol/claude-agent-acp` |
| Codex | `codex-acp` | `npm install -g @agentclientprotocol/codex-acp` |
| Goose | `goose acp` | see github.com/block/goose for its installer |
| Gemini CLI | `gemini --acp` | `npm install -g @google/gemini-cli` |
| OpenHands | `openhands acp` | `uv tool install openhands` |

One that your workstation lacks shows *(not installed)* with the command to
add it. One that needs signing in says so when you send your first message,
with the command to run in the terminal.

What holds it to Pantheon's rules:

- **Its file reads and writes go through Pantheon**, which refuses anything
  outside the project and asks the same gate Pantheon's own agent asks, with
  your rules, your rung and your Computer Use setting. A *Never* rule refuses
  it with no card, as it refuses Pantheon.
- **Its commands, edits and fetches that it asks about** are judged as the
  Pantheon step they are (a command as `bash`, an edit as `write_file`, a
  fetch as `web_fetch`), by the same gate. Something Pantheon cannot read
  always comes to you as a card.
- **Its questions are Pantheon's approval card**, with the gate's own
  sentence and Pantheon's answers: *Allow for this task* (the rest of this
  message), *Allow for this chat* (the rest of this session; a *Never* still
  holds) and *Deny*. Where your rung keeps rules, the card offers the same
  "stop asking" rule it offers for Pantheon's own steps. Whatever you answer,
  the agent is only ever told *allow once*, so it asks again next time.
- **Each is started in its own asking mode** where it has one (OpenCode asks
  before edits, commands and fetches; Goose runs in approve mode; Codex and
  Claude Agent are put in the mode that asks before each edit).
- **Whatever it changes waits for you to Accept or Deny**, also what it wrote
  with its own tools and told nobody about: after each step and at the end of
  each message Pantheon looks at the project itself. That holds when you stop
  it or it crashes. What you change in the Code window meanwhile stays yours; a
  file you change in the terminal while it works is listed with its changes.
  A file it deletes isn't on that list: the Changes view shows it and puts it
  back.
- **A checkpoint is taken before each message**, so its changes can be put
  back from the Changes view.
- **Its network is your workstation's**, behind the workstation's gate.
- At most three run at once per person; they stop after ten idle minutes,
  when you pick another agent, or when the window closes. Nobody else sees
  them.

An agent that runs a command or changes a file with its own built-in tools
without asking first cannot be stopped beforehand: that is why each is started
in its asking mode, and why what it changed is reviewed afterwards. The review
covers the project's files, not what a command did outside the project.
