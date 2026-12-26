# When a message to an agent was for Apollo

You are talking to one agent and type something that was for Apollo: *"put someone on the invoices too"*,
or *"Apollo, how is the kitchen goal doing?"*. The agent doesn't do it and doesn't shrug. It passes your
message on, says so, and Apollo answers in its own chat. There is no setting and nothing to learn.

## What you see

| Your message | What happens |
|---|---|
| For the agent (nearly all of them) | The agent answers as always. Nothing is said about Apollo |
| Clearly for Apollo | The agent leaves it alone. *Passed on to Apollo* with **Open Apollo** and **Take it back** |
| A part for each | Apollo gets it and the agent does its own part. Each is told to leave the other's alone |
| Could be either | The agent keeps it and answers. Under your message: *Was this for Apollo?* with **Pass it on** |

Apollo's chat shows the same message, in your words, with *You said this to Topic Watcher, who passed it
on* and the same **Take it back**. Taking it back works from either side: Apollo stops, a goal it started
from the message is stopped, and the agent gets your message. Words you took back are never passed on again.

## Where it works

| Where you type | What a message for Apollo does there |
|---|---|
| A chat with a summoned or hired agent | Goes to Apollo instead of the agent |
| A word to an agent that is still working | Goes to Apollo; the agent's run goes on as it was |
| A goal lead's own chat | Goes to Apollo; the lead isn't run for it |
| The answer box under a lead's question in Apollo's pane | Goes to Apollo; the question stays open |
| The answer box on a board card | Goes to Apollo; the card keeps its question |
| The agent in the Code window | Goes to Apollo; no checkpoint, no edits |
| An outside agent in the Code window (ACP) | Goes to Apollo; the outside agent never sees it |
| A voice call with an agent | As in its chat, and the call says where it went |

It is one Apollo, so Chat and Apollo's own page both show it. A plain chat with no agent in it is left
alone: there is nobody there to mistake for Apollo.

## What holds

- **Only your own typed words decide.** Not a file, a page, a quoted or fenced block, a tool's output or
  the agent's reply. Nothing an agent reads can send a message away.
- **Nothing new is granted.** It arrives as a turn of yours in Apollo's chat, through the same door, so
  approvals, budgets, what an agent may do and read-only spaces hold as if you had typed it there.
- **Nothing leaves an airgapped space.** It goes to the Apollo of the space the agent works in, or
  nowhere. A labeled chat's message goes only to a chat that holds its labels. When the agent runs on a
  local model and Apollo on a cloud one, Apollo gets the message and nothing of the talk before it.
- **Nobody chats, guests in a shared chat and API tokens never pass anything on.**
- **It can't go in a circle.** Only words a person typed are looked at, never what Apollo tells an agent.

## How it is told

A quick reading that costs nothing looks for words that could concern Apollo. Most messages end there.
For the rest, the agent's own model answers short one-word questions, asked in different ways
(`src/apollo/passback.py`). Only when the answers agree is a message passed on. When they don't, or no
answer comes in time, the message stays with the agent and the page asks.

So the cost is two or three one-word answers on the few messages that could concern Apollo, on the model
the agent already runs on, and none on the others.

## How often it is right

Measured with `scripts/passback_suite.py` on `scripts/passback_cases.json`, on a processor with no graphics
card, each model as a 4-bit GGUF under llama.cpp, temperature 0. These 131 messages were never used to word
a prompt. They are hard on purpose: most of the ones for the agent name Apollo or sound like it. Of 40
everyday messages with neither, one was looked at and none was passed on.

<!-- results -->
| Model | Clearly for Apollo (44): passed on · asked · kept | For the agent (58): kept · asked · passed on by mistake | A part for each (11): split · asked · whole to one | Nobody could tell (18): kept · asked · passed on |
|---|---|---|---|---|
| Gemma 4 E4B | 40 · 3 · 1 | 46 · 8 · 4 | 4 · 7 · 0 | 12 · 5 · 1 |
| Qwen 3.5 4B | 33 · 9 · 1 | 47 · 9 · 2 | 8 · 3 · 0 | 14 · 4 · 0 |
| Llama 3.2 3B | 21 · 8 · 15 | 54 · 1 · 3 | 0 · 5 · 6 | 18 · 0 · 0 |
| Ministral 3 8B | 32 · 11 · 1 | 53 · 3 · 2 | 1 · 9 · 1 | 17 · 0 · 1 |
| Qwen 3.5 9B | 40 · 2 · 2 | 52 · 5 · 1 | 6 · 3 · 2 | 15 · 2 · 1 |
<!-- /results -->

A row can add up to less: Qwen 3.5 4B read one message for Apollo as having a part for each. *Kept* in the
first column is a miss: the agent answers and nothing offers to pass it on. Saying so in the next message
(*"that was for Apollo"*) passes it on or asks, and Apollo sees what you said before. Of these five, Llama 3.2 3B is too small for
this: it keeps a third of what was Apollo's, though it seldom sends away what wasn't.

One set (87 messages, `test`) was measured with Gemma 4 before the last change and showed 5 of its 40
messages for the agent passed on by mistake, most of them only mentioning Apollo. That is why there is a
look at how Apollo's name is used. It is 3 of 40 now, and 1 of 18 on the set written after (`fresh`).

Run it on your own model:

```
python scripts/passback_suite.py --url http://127.0.0.1:1234/v1 --model your-model
```

## Known limits

- One local model answers one thing at a time. A word to an agent that is busy generating waits up to
  8 seconds for the look. If no answer comes, a message that opens with *"Apollo, ..."* is passed on
  and any other gets *Was this for Apollo?*.
- A message passed on from a word to a working agent or from an answer box runs with Apollo's shell and
  web search off, unless the page said they were on.
- **Take it back** stops Apollo and what it started. It can't undo a step Apollo had already finished,
  such as a mail you approved in between.
