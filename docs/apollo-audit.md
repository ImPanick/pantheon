# Apollo wiring audit

Tree audited: `dev` at `cbdd32a9`, on 2026-11-25. Every feature in the Apollo brief was traced from its control, through its route and engine code, to the model call, and back to what the board shows. There are 208 rows in nine areas. Each row is classed as it stood at that commit:

- **Wired**: the whole chain connects.
- **Half-wired**: part of the chain exists and part does not, so the feature does not do what its control says.
- **Dead**: code that nothing reaches.
- **Missing**: the brief asks for it and no code exists. The brief names three classes; this fourth keeps a feature that was never started apart from one that was half built.

The **Now** column says what the branch `claude/project-thread-p0vv5e` has done about the row: **Fixed**, **Partly** (with what is still open), **Open**, or **Open: your call**. The audit was shown before any screen was changed. The screens were changed after it, and only where a row asked: the board, the pane's goal view, Apollo's lines in the thread, and the page at phone width. The approved theme, the layout language, the wide deck grid, the Chat/Apollo switch and per-goal leads are as they were, and `tests/test_apollos_page_keeps_its_rows_and_command_line_in_place.py` pins them. That test was changed once, on purpose, on 2026-12-02: it pinned the split between the deck and the conversation, which the owner asked to change (below).

## Does a goal run end to end?

**At `cbdd32a9`: no.** Pressing *Start it* wrote a lead and started its run. Five breaks then stopped the goal, in the order a goal met them:

1. **The lead could not hand work on.** Every `fleet` result was classed as outside content (`src/tool_capabilities.py:1676-1689`), so looking at the roster armed the gate, and the `delegate` that followed parked the run on a card reading "allow fleet?" (`src/tool_capabilities.py:1930-1942`). The card showed under Needs you while the goal still read Working.
2. **Nobody on the goal could touch the workstation.** A lead written for a goal held `web_search, web_fetch, read_file, ls, update_plan` (`src/apollo/goal_lead.py:47`), and a teammate is cut to its lead's kit (`src/apollo/fleet.py:131`). No agent on any goal could run a command, write a file or use the screen.
3. **The plan was thrown away.** The lead's `update_plan` call became a `plan_update` event that the scheduler's loop never read (`src/task_scheduler.py:6717-6856`). The board's Plan drew the task tree (`static/js/apolloDeck.js:518-526`), so the plan was the goal's own title.
4. **Tokens always read 0.** The board summed token rows by the run's id, and those rows are written only for chat turns (`routes/chat_helpers.py:1296`, `src/events.py:226`). No lead's run ever counted a token, on a local or a paid model, so no budget could bind either.
5. **Working was written before any run and never taken back.** `src/apollo/runs.py:223` set Working as the run was prepared. Only a finished run (`src/task_scheduler.py:6349`) or an exception in the executor (`src/task_scheduler.py:4849`) told the goal anything. A run that timed out, was denied, lapsed, was stopped, skipped, put off for room, or cut by a restart left the goal reading Working for good.

**On this branch: yes, on a scripted model, in the engine and in a browser.**

- **Live.** Against this branch's server, with the real workstation container and a scripted model on the model endpoint, the goal "Update the workstation with apt and install Docker" went Done in about 19 seconds. The lead wrote its plan and ticked every step, handed the shell work to a teammate it wrote, the teammate ran `apt-get update`, installed `docker.io` and read `docker --version` (Docker 29.1.3) inside the workstation and reported up, the lead reported, and Apollo's chat got one Done line. Tokens were counted. With Computer Use on there were no approval cards. With it off there were three, one per command.
- **In CI, the engine.** 45 goals in `tests/test_apollos_goal_suite_*.py` run through the real scheduler, agent loop, approval gate, `fleet` and `update_plan` tools and Apollo's own routes. Only the model and the far end of the workstation are scripted (`tests/helpers/apollo_world.py`).
- **In CI, the page.** `tests/test_every_apollo_control_answers_in_a_browser.py` boots the real app against a scripted model and drives headless Chromium through 47 presses, at 1440 by 900 and at 390 by 844, with three goals running under them: one that parks on an approval card, one that is stopped and then answered, and one that only talks and is run again and marked done. Every press must show something within a second, nothing may overlap or run off the side, and the page must never freeze.

**Not yet proven: a real local model.** `scripts/apollo_goal_suite.py` drives real goals through the same door as *Start it* against whatever model a running Pantheon is on, and checks what the scheduler recorded, never the lead's own report. It has not been run on one: there is no local model in the sandbox this was built in. On the owner's machine, from PowerShell:

    docker compose exec pantheon python scripts/apollo_goal_suite.py --user YourUserName

Put the Pantheon account's name in place of `YourUserName`. The two goals that write files work in a folder of that run's own in the projects folder (`apollo-suite-<month day>-<hour minute>`), so the runner can be run as often as wanted. With Computer Use off, add `--allow` and it answers each card with *Allow once*.

## Counts

| Area | Features | Wired | Half-wired | Missing | Dead | Fixed here | Partly | Open |
|---|---|---|---|---|---|---|---|---|
| The goal loop: from a stated goal to a report | 21 | 5 | 14 | 2 | 0 | 12 | 2 | 2 |
| The fleet: delegate, ask, review, report, escalate | 26 | 9 | 15 | 2 | 0 | 8 | 3 | 6 |
| Real hands: the workstation and the phone | 18 | 6 | 9 | 3 | 0 | 2 | 3 | 7 |
| The surface: the Chat/Apollo switch, the chat and the deck | 26 | 10 | 14 | 1 | 1 | 6 | 4 | 6 |
| The control pane, the activity view and the task chat | 34 | 15 | 16 | 3 | 0 | 4 | 3 | 12 |
| Spaces | 23 | 11 | 9 | 3 | 0 | 1 | 1 | 10 |
| Memory, voice, trust and rhythm | 18 | 7 | 11 | 0 | 0 | 2 | 1 | 8 |
| Model-agnostic: server rules, tool calls, caps | 27 | 6 | 18 | 3 | 0 | 7 | 9 | 5 |
| Accounts and isolation | 15 | 10 | 5 | 0 | 0 | 1 | 1 | 3 |
| **All** | **208** | **79** | **111** | **17** | **1** | **43** | **27** | **59** |

## What this branch changed

Each line is pinned by a test in the files named at the end of this section.

**Starting, handing off, working**

- A lead's own team actions no longer ask and no longer arm the gate: `roster` is a read, and `delegate`, `ask` and `escalate` put work or a question on the person's own board. `propose_agent` still asks. What a teammate is handed, and what it reports, still reach the next agent as outside content, so that agent's own gate is armed from its first step.
- A lead written for a goal holds a working kit: the shell, the file tools and `computer`. Its work is allowed only while the person's tools run in their own workstation (`goal_lead.held_now`). Deleting, writing over something, sending, and writing to the person's own stores always ask.
- The lead is told to write its plan first, that its shell is the person's real workstation, and to tick each step before it reports. A second run is handed the plan the first one left and carries on from its first open step.
- A teammate whose run cannot start says so on its task. A lead whose run is still going is not started a second time. A run put off for room says so and starts when a slot frees.
- A saved roster agent leading a goal owes its report, not the mail or file its usual job promises.
- Stated rules and preferences ride into every lead's and teammate's run, scoped to the goal's space.

**Coming back honestly**

- A moment after any run of a lead lets go, the goal is asked what is true (`runs.settle`). A goal whose run timed out, was denied, lapsed, was stopped, skipped, or cut by a restart asks the person, with the reason. Working goals are settled when the scheduler starts.
- A goal is not Done on its lead's word alone in three cases: its plan still has open steps, the lead only talked (no plan, no tool, nothing handed on), or the model answered nothing or the endpoint failed. Before this, a goal whose model was unloaded read "Done: The model returned an empty response."
- *Run again* un-parks a lead whose hire had been parked. A parked hire waits in Agents for its switch, and a goal's lead is not listed there.
- The person's answer to a lead's question reaches the lead's next run. A reviewer is handed the work it reviews. A change request from the person reaches the lead.
- An approval card that has been answered is no longer announced. Before this, its "waiting for your yes" notice, with an Answer button, came up on the next poll or the next page.

**The board**

- **Plan** is the lead's own steps, ticked as the lead ticks them, with "2 of 3 done" in its title. Before, it was the goal's title again.
- **On it now** follows whoever is working, the lead or the teammate it handed the work to: what it is saying, its last steps in plain words, and whether it waits on a card, waits for room, or has stopped. It is read between the deck's polls, and only that part of the board redraws.
- **Tokens** are counted on any model as the run spends them and never read lower than they did. A goal's card, its board and its view in the pane show one number, its whole team's. Only a paid model is charged to the goal's budget; a teammate charges the goal above it.
- **Stop** is there while anyone on the goal works and reaches every run on it. **Run again** and **Mark done** are there when the goal asks. A done goal offers neither.
- A goal parked on a card reads "Waiting for your OK", and the card says who asks, to do what, and shows the exact command, file or message.
- A poll never wipes an answer being typed, on the board or under Needs you. A request that never answers is given up on, so the deck keeps polling.
- *Start it* reads "Starting…" at once, and its toast says why when the goal did not start.

**The pane**

- A goal's view names its lead by name instead of `goal-<twenty hex>`, shows its plan as ticks, its tokens so far and its real state, holds the approval card the goal waits on, and has Stop, Run again and Mark done.
- The docked pane says what Apollo is doing once, not three times.
- Two switches, both on by default (the owner's decision of 2026-11-26, "Keep both, add an off switch"): **Let Apollo adjust its voice** in the Voice section, and **Offer to just do it** under Apollo just does. Each is per person. With the first off, a nudge is refused and Apollo is no longer told it may adjust its voice; pushback is untouched and the person's own dial changes still work. With the second off, no offer is made, an open offer is withdrawn, and a kind already granted is asked about again; the grants come back when it is switched on.

**The chat**

- Apollo's lines about a goal go to the chat of that goal's space and are drawn in the open thread on the next poll, with no reload. Each carries its goal's row: the state, the lead, how far the plan has got, and one press opens the goal.
- The New goal form leaves an "On it" line. In Apollo's own chat the `apollo` tool is no longer withheld on a turn that mentions the web, today, news or a rate.
- A quiet check-in stays out of the chat. Before this, every check-in wrote "Apollo's check-in." into the thread even when nothing had changed.
- `GET /api/apollo/state` answers the name the person chose for Apollo. An `ask` names its asker by name.

**Phone width**

- Under 720px of deck, Apollo's bar is two rows: its name and the Chat/Apollo switch, then its space and its buttons. In one row a phone left 180px for about 350px of controls, drawn over each other and over the switch.
- The deck is one column that scrolls as one, each panel as tall as what is in it. Before, three panels shared the deck's height, each cut off inside its own scroller.
- Pressing a goal brings its board into view. The pane is a full-screen sheet, and the space menu opens inside the page.

Tests: the goal suite (`tests/test_apollos_goal_suite_runs_a_goal_end_to_end.py`, `..._asks_only_when_it_should.py`, `..._comes_back_to_you_honestly.py`), `tests/test_a_goals_board_reads_its_leads_plan_tokens_and_run.py`, `tests/test_apollo_tells_its_leads_what_you_said_and_stays_quiet_between_goals.py`, `tests/test_apollos_board_ticks_the_plan_follows_the_run_and_stops_js.py`, `tests/test_apollos_pane_names_the_lead_ticks_the_plan_and_stops_js.py`, `tests/test_apollos_lines_reach_the_thread_without_a_reload_js.py`, `tests/test_apollos_two_switches_turn_its_own_adapting_off.py`, `tests/test_every_apollo_control_answers_in_a_browser.py`, and nine files updated on purpose where this branch changed what they pinned. All 45 Apollo test files pass together (519 tests).

## What a review of the branch found

Before the pull request, the whole branch was read again by four reviewers, each told to find what was wrong: one on the engine, one on the approval gate, one on the routes and one on the page. They found 17 defects. Some were this branch's own, and some were older and only mattered once a goal could run. All 17 are fixed, each with a test that fails on the code as it was.

**The engine**

- **A run put off for room ran twice.** A lead that came up against the limit on runs at once was retried by the scheduler two minutes later, even after a freed slot had already started it, and even after the person had pressed Stop. Every start of a lead now goes through one door (`TaskScheduler.start_apollo_run`). It starts nothing while a run of that lead is in line or going, and it takes the retry back. A run is also refused when it is planned for a goal that is done or was stopped (`runs.held`).
- **Run again pressed twice started two runs** of the same lead, and Stop then reached one of them. The same door refuses the second, and the buttons now wait for their answer.
- **A goal could wait for ever on a team that had finished.** When the lead's own run ended without a report after its teammate had reported, nothing was left to start it. The goal now asks.
- **An answer given while the asking run was still wrapping up was lost.** The run that landed cleared it unread. It is now kept until a run has been handed it, and the run that lands hands over to a new one.
- **A run that was stopped, or ran out of time, counted no tokens.** What it streamed is now counted when it is cut, so the board and a budget see it.
- **Mark done was one row's state and nothing else.** A teammate marked done left the goal above it waiting on its team for good, and a goal marked done left its teammates running. Mark done now goes through the fleet (`runs.marked_done`), from the board, the pane and Apollo's own tool: what is open under the task closes, its runs stop, and a teammate's task reports up so its lead carries on.
- **The board read "Waiting for your OK." under a goal that was working**, for as long as the run went on after the card was answered.

**The approval gate**

- **A lead could hand an edit to a teammate that was not asked.** A hire whose kit can send nothing out is lifted past the question, because a person chose that kit. A lead chooses its teammate's kit itself, so a written lead's run no longer gets that lift (`runtime.plan_for_task`). The second look, below, widened this to any agent a lead hands work to.
- **"Just do it" answered every card for a tool, a delete included.** It now never answers a call that deletes or overwrites, and an Allow of one earns nothing toward an offer (`trust.always_asks`). It also turned out that the card Apollo was to answer itself never was answered: the answer read a row its session had already let go of. That is fixed, so a kind the person granted is now really answered.
- **The assistant could turn its own switches back on.** Apollo reaches every route of its person's through its own loopback. Turning either switch on, and a yes to an offer, are now the person's alone (403 for the loopback and for a token). Turning one off stays open.
- **The question a lead asked rode into its next run as trusted text.** The person's answer is theirs and stays trusted. The question, which a run wrote from what it had read, is now handed over as outside content.
- **`fleet roster` asked for a yes.** Looking at the roster is a read, and it is now among a written lead's reads.

**The page**

- **An approval card showed the first 1,200 characters** of what it approved, with no sign of the cut, and Allow once approved all of it. The card now shows every line.
- **On a phone, older lines of Apollo's were drawn at the bottom of the thread** and again in their place, because the thread drew 8 rows and the reader asked for 12. Lines older than the page reaches are left to the pager now. (The first fix drew only what came after the newest row on the page, which the second look, below, found too narrow.)
- **One failed read closed the open goal** and threw away the lead chat with what was typed in it. Only a goal that is gone (404 or 403) goes home now; anything else says so on the status line and waits for the next poll.
- **A screen reader was flooded while a run streamed.** *On it now* and the token line are redrawn every second and a half inside a live region. They are now kept out of it; a goal that moves is still read out.

**The proof itself**

- **The runner for a real model passed "apt ran" for a lead that only planned.** A plan is a recorded step too, and its words are the goal's own. The runner now counts only commands and file writes that ran, and goal 4 must both write its file and run it.

The reviewers' own second pass (three skeptics per finding) and the reviewer for the style sheet did not run: the session's usage limit cut them off. Each finding was checked instead by writing its test first and watching it fail on the code as it was. The style sheet is checked by the browser test, which looks for overlap and clipping at both widths.

## What a second look found

The fixes above were then read again as one patch, by three reviewers (the engine; the approval gate, the routes and the runner; the page) and a fourth for what the first three had led to. Each finding went to a second reader whose job was to refute it. The full test run and the writing of each test turned up more. Ten defects came of it, and each is fixed with a test that fails on the code as it was.

**The engine**

- **A goal could be sent back to you just as its team reported.** A teammate's report moves the goal above it back to Working, and its lead's next run starts a moment later, once the run that reported has let go of its slot. A goal is also asked what is true three seconds after its lead's run lets go. Asked between the two, the goal read Working with a run that was over, said "It ended without a report" and went back to the person, while the lead ran anyway and its report was thrown away. One goal of the suite failed this way once, on a loaded machine. The run whose report was taken is now kept (`ApolloProgress.landed_run`). A goal that reads Working after it is owed its next run: it is asked again instead of failed, for two and a half minutes at most, and then asks with "Its next run never started." A start the scheduler refused, and a server restart, are said at once. The same held for a lead that runs again with an answer given while it was still talking.
- **The same race was still open after a run that had waited on a card.** A run that parks on an approval card keeps its start time when it is resumed. A start that was refused while it was parked is written as a run that did not start, and that row sorted after it, so the run that went on to report was not read as the last one. The last run is now the one that ended last (`runs.run_now`).
- **Run again, pressed while the lead that asked was still talking, was dropped and said "started".** The board shows a lead's question as soon as it asks, with Run again beside it, while that run is still on its last words. Pressed there with no answer typed, the question was cleared, the goal read Working, and nothing started, because one run of a lead goes at a time. The asking run's last words were then taken as the goal's report: Done on them, or sent back with "steps of its plan still open" and the lead's own question gone. The press is now refused in words ("Its lead is still finishing its last run. Try again in a moment.") and the question stays. An answer typed there was already handled, and still is.
- **Tokens could be counted twice when Stop landed as a run parked on a card.** A run that parks counts what it streamed so far, and was marked counted only after that count was written. A Stop, or the run's time limit, that landed during the write had the run's way out count the same stretch again. It is marked counted before the write now.

**The approval gate**

- **An agent from the roster that a lead handed work to was not asked.** The first review closed this for a teammate a lead writes. A lead can also name a saved agent, whose kit is then cut to the lead's own. A files-only one made a write with no card, and a web-only one fetched an address that held what the lead had read. No agent working what another agent handed it gets that lift now (`runtime.plan_for_task`). An agent from the roster that leads a goal itself keeps it, and so does every ordinary hire.

**The page**

- **A line Apollo posted while a reply was being written never showed.** The first review's fix for the thread's order on a phone drew only lines that came after the newest row on the page. A reply is saved when it ends, so it sorts after a Done or needs-you line that landed during it, and that line was then skipped on every later read, until a reload. The same happened to a line that landed in the seconds before a send. What is left to the pager is now what is older than the page reaches; everything after that is drawn (`sessions.js: showPostedLines`).
- **A goal whose first read failed left another goal's board under its name.** Keeping the board through one failed read was meant for the goal the board already shows. A goal just pressed has no board yet, so the page kept the goal that was open before, with its Stop, Mark done and lead chat live, while the rail marked the new one as open. That press goes home, as it did before the first review, and a toast says why.

**The runner for a real model**

- **It judged from one line of each call.** It read the board's answer, which is the first line of each call and the last twelve steps. A goal whose lead ran `cd` and `python3 hello.py` in one call was reported NOT PASSED with the work done. The run route now answers every step with all the lines its log keeps when asked (`?whole=1`), and the runner asks.
- **Its fourth goal could not be made.** Its title was 130 characters and a title is 120 at most, so the board refused it before any model was asked anything. It has a short title now and says the rest in its brief, and a test starts every goal of the runner through the real route.
- **A second run of it would have stopped on a card.** Writing over a file always asks, and the two goals that write files named one fixed folder. They now work in a folder of that run's own.

Two findings were set aside, and why:

- **No migration for the columns of `apollo_progress`.** The reviewer was right that a database holding an older shape of that table would fail. No such database exists outside the sandbox this was built in: the table is new in this pull request and is in no commit on any branch, so every install gets it whole when it is first made. A later change to it will need a migration; this one does not.
- **A lead's next run can be handed a team report it has already read**, when the goal comes back with "Its next run never started." The second reader showed the same happens on the code as it was before any of this work, in more cases. It costs some tokens and sticks nothing, and it is left as it was.

## What the browser test caught

Each of these was live on the page, found by clicking it, and is fixed above.

1. Apollo's bar drew its controls over each other and over the Chat/Apollo switch at phone width, and the chat's menu covered the pane's button.
2. The one-column deck cut its panels off, and the New goal button drew over an answer box.
3. A card answered on the board came back as a "waiting for your yes" toast with an Answer button on the next page.
4. *Run again* on a done goal did nothing but refuse.
5. On a phone, pressing a goal changed nothing in view, because its board was below the fold.
6. The chat's menu reached 4px into the Chat/Apollo switch on the desktop.

## The deck and the conversation share the page (2026-12-02)

The owner's test of the merged branch, 2026-12-02: *"we have a chat mode but then the goals box above takes up 90% of the real estate on screen. Can we re-ogranize this better? optimize the display of information/cards"*. Row 4.18 had found it and it was still open: the deck took every pixel the command line left, whatever it held, and the conversation was capped at 22% of the window. Measured at his window (2522 by 1308, the control pane in the sidebar, the workspace open beside the page), an idle deck was 821px over a 288px conversation.

- **The deck is as tall as what it holds**, up to a share of the page, and the conversation has the rest. At that window an idle deck is one row, 94px over a 1009px conversation. A goal's board stops at 40% of the page and scrolls inside itself.
- **A handle between them sets the share.** Drag it, or use the arrow keys; a double-click or Enter gives the split back. The share is a ceiling, not a height, so an idle deck stays short whatever was dragged. A deck that shows all it holds cannot be dragged taller, and a pointer below its foot leaves the share as it was. Its pointer says up only there. Where the handle could change nothing (an idle deck, two lines tall) its grip is not shown. The share is kept in the browser.
- **A phone is as it was**, and so is any window 768px wide or less. Its deck also holds the control pane, so it is never a strip: it has what the conversation leaves, the conversation up to 22% of the window, and there is no handle. Measured against `dev` at 390 by 844 in twelve states, every box is the same size. The one thing that reaches it is the thread's own: someone on the newest line stays on it when the deck draws a goal's row under it. Giving the conversation more of a phone is a change of its own, not made here.
- **The board spends width before height.** Home is a strip of three readouts side by side (the headline and spend, Running now, Since you last looked), and a goal's sections sit in two columns (what is to be done, who is doing it) with the goal's buttons beside its name. Where the board is under 560px wide, or the window under 769px, both are one column in the order they always had. No words changed.
- **A panel is as tall as what it holds.** Needs you with one card is the card, not a column of glass. Beside Home's strip, with nothing needing the person, it is the strip's row: the two end on one line and their labels start on one line. That holds while the strip is a short band; once a readout lists a third goal the board is a column, and *Nothing needs you* stays one quiet line at its top.
- **The conversation keeps its newest line** when its box changes height: a card arriving, a goal opening, the handle. Someone who has scrolled up to read is left where they are, and the page's jump-to-latest button is told to look, so it shows once the newest line is far below. The rows the deck draws in the thread under Apollo's lines do the same: they make the thread longer in the pass that fills the deck, and someone on the newest line stays on it. Before, switching to Apollo left a long thread at its top, with no jump button.
- Between 900 and 1099px of deck, with the pane in the sidebar, Needs you is a column beside the board but took the 168px cap meant for the strip it is in narrower layouts: an approval's *Allow once* and *Deny* sat inside a scroller. Found while measuring this, and fixed.
- *Earlier* scrolls in its own box under the handle, so a long list no longer takes the conversation's room (from 769px of window, with the rest).

Before anything is said there is no conversation to share the page with: the deck may have it, no handle shows, and the command line stays at the foot.

Three reviewers then read the change before it was offered: one measured the stylesheet at 224 window sizes and states against `dev`, one read the script, and one used the page in a browser at the owner's window, a laptop's and a phone's. A fourth, set to break the tests, was cut off by a usage limit; its job was done by hand instead: each of 41 parts of the change was taken out in a copy to see that a test noticed, and 15 of them in the real browser. Two were noticed by nothing, and have tests now. What the reviewers found, each fixed with a test that fails without the fix:

- **In a window too short for everything, the deck is what gives way.** *Earlier* was squeezed to its heading when nothing had been said and a goal was open, and a long draft in a short window pushed the foot of the command line out of the page. The deck now shrinks first, and the conversation's few lines are a wish, not a wall.
- **A card waiting where Needs you is a strip over the board** took 168px of a deck held to 40%, and left the board its header. The first answer was 56% for the deck there, which at 1440 by 900 is the page the owner sent back with a conversation 7px shorter. The deck's own share is half the page there while something waits: 245px of conversation where there were 198px, and 156px of plan under the goal's header where there were 65px.
- **Home pressed with a card waiting, in one column**, scrolled the deck to the board and left *Allow once* and *Deny* in view with the command they are about above the deck's edge (1440 by 900 with the workspace open; the deck is 360px there, where it had 464px). Where the card and the board's head both fit, the deck stops at the card's first line. Where they do not, the board that was pressed for still wins.
- **A window between 720 and 768px wide** had the new panels with the phone's split. Panels as tall as what they hold start at 769px, where the handle does.
- **The handle has rows of its own.** Five of its twelve were under the conversation, and in one column its top half lay over the deck's last line.
- **A drag follows the pointer that took hold.** A second finger, a lost capture, or leaving Apollo mid-drag no longer leaves the page listening or saves a share nobody chose.
- **A share saved in a tall window keeps the 96px floor in a short one.**
- **A conversation that fits its box is at its end.** Where the person is was kept from their last scroll, and a new conversation scrolls nothing: after reading the old one back to its first line, the new one's latest reply was cut off when a goal opened.

The fixes above were then read once more as one patch: a reader of the diff and a tester in a browser, with a second reader set to refute each finding. Six held, all small, and each is fixed with a test that fails without the fix:

- **The change still reached a narrow window in three places.** A goal pressed on a phone with a short card waiting, before anything is said, stopped at the card and left the board 440px down the deck (the deck has the page there, so the card and the board's head both "fit"). The card is now kept only with the control pane in the sidebar's place, where the board comes straight after Needs you; with the pane in the deck, which is always so on a phone, the board comes to the top as it always did. *Earlier*'s own box, and Home's strip and a goal's two columns on a board 560px wide in a window under 769px (a small tablet upright), now start at 769px with everything else.
- ***Nothing needs you* was stretched to the height of any Home**, an empty column of glass beside a long list, and beside an idle strip whose readouts are stacked (900 to 921px of column). It is the strip's row only while the strip is a short band and a row.
- **The half-page share was switched on by the wrong card.** The open goal's lead chat draws its own approval in the board with the same class as a card in Needs you; with nothing waiting in the strip, the conversation lost a tenth of the page. Only a card in Needs you counts.
- **Home pressed from the foot of a goal's board, with a card waiting,** left the card half above the deck's edge: Home's head was already in view, so nothing moved. The deck goes to the card's first line there too.
- **Three tests were easier to pass than they read.** The row test drew two rows (72px), under the 80px that still counts as the end, and passed with the question asked too late; it draws three. The 72px of board that counts as its head showing, and the 80px, were pinned by nothing; each now has a case either side.

The reader's own check took 23 parts out, one at a time; six went unnoticed, five of them are noticed now, and the sixth (a reference not dropped when the deck is taken off the page) changes nothing a test can see.

Tests: `tests/test_apollos_page_keeps_its_rows_and_command_line_in_place.py` (changed on purpose: it pinned `flex: 1 1 0` on the deck; the three columns, the pane in the sidebar's place and the switch are pinned as they were), `tests/test_apollos_deck_shows_the_plan_and_who_is_on_it_js.py`, `tests/test_apollos_lines_reach_the_thread_without_a_reload_js.py`, and real pixels in `tests/test_every_apollo_control_answers_in_a_browser.py` at eleven window sizes: 1920 by 1000, 1920 by 620, 1440 by 900, 1280 by 900, 1280 by 560, 1186 by 1000, 1090 by 900, 1024 by 400, 768 by 1024, 700 by 1024 and a phone's 390 by 844. Every new check was run against `dev`, or against the change as it stood before the fix it is for, and failed there.

Found by the same reviewers and left as it is, each for the owner to call:

- **Home with a card waiting, at the owner's window:** the band under the strip, beside the card, is empty (165px with one card, up to 412px with two). The card is shown whole; the conversation could have that band. Not done here: it means the conversation running beside the card, which is a layout of its own.
- **Where Needs you is a strip over the board** its 168px cap cuts an approval's buttons off inside the strip's own scroller. The same on `dev`.
- **A window 768px wide or less** (a phone, a small tablet upright, a narrow desktop window) has none of this: the split it had.
- **The deck's height follows the board while a goal runs**, so the conversation's top edge moves by a few lines as steps arrive. Someone on the newest line stays on it.
- **A new, empty Apollo conversation** is a short strip over an empty page down to the command line.
- **Under the keyboard the handle has the page's one focus ring**, round its whole width, as the other resize handles have.
- **At 1440 by 900 with the workspace open** (one column) an idle Home is 319px of deck over a 332px conversation: its three readouts are stacked there. It was 464px over 198px.
- **A goal pressed with an approval waiting, at 1440 by 900 with the workspace open:** the card is whole and the goal's header is 111px of its 132px, so *Stop* is cut by the deck's edge until the deck is scrolled or the handle dragged. Showing the whole header would mean the card and the header no longer fit together at that size.
- **A menu opened on a message in the thread** (the model's name, the speed line) closes when the deck changes height while its reader is further up the thread. The page closes such menus on a scroll, and the thread is told of one so its jump-to-latest button looks.
- **Seen once and not reproduced:** in one of thirteen new goals made from the control pane on a heavily loaded machine, the thread was left 517px above its newest line with the jump button showing. Forcing the suspected order (Apollo's line drawn in the frame the board opens) ended on the newest line every time.

## What is left, in the order it blocks a goal

1. **No run on a real local model yet** (row 8.13). The runner is written; the command is above. A real model can tick a plan step it did not do. The runner checks the recorded commands for its five goals. A goal of your own is held to what its runs show (`src/apollo/verdict.py`): a tool did something, the last call didn't fail, no step was left open, and its last words are an outcome. Whether the work was the right work for each step is not checked. The runner reads what the run's log keeps of each call, which is its first 400 characters: a command longer than that is judged by its start.
2. **A goal said in chat or by voice is a goal only if the model calls the `apollo` tool.** Only the New goal form is certain (rows 1.1, 1.2, 4.8, 8.2). A goal the model makes in chat shows as the model's reply and a generic tool card, with no goal row (row 4.6).
3. **Apollo's chat can have no model on a fresh account**, and then a goal stops at "No model yet" (row 4.21).
4. **Words typed to a working lead do not reach it.** They start a second turn beside the run, and the lead's chat fills in only when its run ends (row 5.17).
5. **Outputs are the outcome sentence only.** Nothing records the files, commits, pull requests or screenshots a run made (rows 1.13, 5.9, 5.10).
6. **No doing model per task.** Every lead and teammate runs on the model Apollo's chat is on, and nothing routes screen work to a model that can see (rows 1.20, 3.9, 8.7).
7. **Watching.** No live thumbnail in the pane, no browser card, and no screen in the activity view (rows 3.11, 3.13, 3.15, 5.5, 5.6, 5.14).
8. **"Just do it" cannot be earned from the New goal form.** An offer is earned per kind of work, and a goal from the form has no kind (rows 5.21, 7.6, 8.22).
9. **The quality bar, what remains.** The pane waits for all twelve of its reads before it draws and rebuilds an open select (row 5.33); the deck and the pane poll in a hidden tab (row 4.24); the workstation is listed under Computer and under Devices (row 5.34). And while a lead that has asked is still on its last words, the board offers Run again, which is refused in words, and no Stop.
10. **Spaces.** A space has no files of its own (row 6.8). Memory extraction, Brain recall and chat search keep to an airgapped space's edge since `B2954`; between spaces that are not airgapped they are still shared (row 6.7).

## Calls that are the owner's

These are judgments this branch made to get a goal running. Each is one small change to reverse.

- **Hand-offs between the agents on a person's own goal never ask.** Approval still follows the work down: a teammate holds no more than its lead, and its own gate is armed from its first step.
- **Computer Use decides whether workstation work asks.** With it on, shell and file work inside the person's own workstation runs unasked. With it off, the first command runs and each later one asks once anything from outside has been read. It is the existing switch with the existing warning, and it was not turned on for anyone here.
- **Deleting and writing over a file always ask**, even with Computer Use on. That includes a shell redirect (`> file`) when it cannot be known that the file is new.
- **A lead that only talked comes back instead of reading Done.** A goal that is a plain question therefore returns as "take that as done?", which is one press. Ticking a plan with no tool behind it is only talk too, so a goal whose whole product is words comes back the same way, unless a teammate wrote them and a reviewer or the person passed them.
- **A done goal is not run again.** The server already refused it; the button is gone. Doing more is a new goal.
- **"Just do it" never answers a delete or an overwrite.** It still answers what it was earned on (a send, an ordinary command with Computer Use off). A card Apollo cannot read is the person's too.
- **Only the person turns a switch on.** The assistant, and a token, can turn either switch off and say no to an offer, and nothing more.
- **A task you mark done counts as its lead's report.** The lead above it is told you closed it, in those words, and carries on. Marking a goal done closes what is open under it.
- **An agent a lead hands work to is asked what the lead would be asked**, whether the lead wrote it or named it from the roster. A files-only agent that a person hired, or put on a goal themselves, is still not asked.
- **A goal owed its next run waits two and a half minutes for it** before it asks. That is a little longer than the scheduler waits for a slot to free.
- **Run again is refused while the lead that asked is still talking.** The other way to do it is to remember the press and run the lead again when that run ends. That needs one more piece of state on every goal, and the refusal says what is true in one line.
- **Left as they are:** approval cards stay one action each, the limit of 2 agent runs at once, the orb floating at phone width (the vision calls it free-floating), and non-admin accounts hold no workstation until an admin grants one (`core/auth.py:38`). The last is why "every person has a workstation by default" is half-wired (rows 3.1, 3.2, 9.6), and why such an account still gets the canned "No active workspace is set" line (row 3.4).
- **Docker in the workstation.** Without KVM the workstation is a container. `apt-get install docker.io` works there and `docker --version` answers, but the Docker daemon cannot start (the container is not privileged and runs no service manager). `docker run` needs the VM backend, or a decision to give the container more than it has now.

## The question that was asked, and its answer

The brief says not to build two features either way without asking: dials that adapt from reactions with a one-tap undo, and a "just do it" offer after clean approvals. Both were already built and live in `dev` (rows 5.21, 5.28, 7.6, 7.9). Asked on 2026-11-26, the owner chose **"Keep both, add an off switch"**. Both stay on by default, and each has its per-person switch in the pane, described above.

## How this was checked

- Nine tracing passes each read one area of the frozen tree and wrote its rows, with a file and line for every claim.
- All 1,235 file and line citations were checked by script to exist in that tree, and a sample was re-read by hand (one was two lines off).
- The **Checked** column says **run** where the row's behaviour was exercised on this branch, live, in the suite or in the browser test, and **read** where it rests on reading the code. A row marked Wired and "read" means "reads as connected", not "proven".
- Every row marked Fixed was re-read against this branch's code before this file was written. Rows whose fix covers part of the gap are marked Partly and say what is open.
- The brief's "Pantheon Apollo outline" was not available, so the feature list is the brief's own.

Row numbers are `area.row`. Each area has a table and then the trace of every row.

## 1. The goal loop: from a stated goal to a report

| # | Feature | At cbdd32a | Now | Blocks a goal | Checked |
|---|---|---|---|---|---|
| 1.1 | 1. Goal stated in Apollo chat makes a task (talk model calls `apollo` create_task) | Half-wired | Partly | yes | read |
| 1.2 | 2. Goal stated by voice (Call) | Half-wired | Partly | yes | read |
| 1.3 | 3. New goal form -> POST /api/apollo/tasks -> lead written -> run prepared -> run started | Wired | Wired |  | run |
| 1.4 | 4. Apollo's one-line reply and the goal card (title, lead role name, plan, state) | Half-wired | Fixed |  | run |
| 1.5 | 5a. Lead written per goal: never in the roster, short role name | Wired | Wired |  | run |
| 1.6 | 5b. The written lead's default kit, and whether it can act on the workstation | Half-wired | Fixed | yes | run |
| 1.7 | 6. Endpoint and model of the lead run; no model on the Apollo chat; no model anywhere | Wired | Wired |  | run |
| 1.8 | 7. Tokens through the model within seconds: every gate, defer, queue and cap | Half-wired | Fixed | yes | run |
| 1.9 | 8. The lead plans on the model; where a plan is stored; what the board's Plan draws | Half-wired | Fixed | yes | run |
| 1.10 | 9. Live progress while a run is working (tokens, steps, tool calls) | Half-wired | Fixed | yes | run |
| 1.11 | 10a. Run end: report_landed -> Done or Needs you, outcome line | Wired | Wired |  | run |
| 1.12 | 10b. Run end: one line in Apollo's chat | Half-wired | Fixed | yes | run |
| 1.13 | 10c. Run end: Outputs (files, commits, PRs, documents, screenshots) | Half-wired | Open |  | read |
| 1.14 | 11. Run failure, never started, over budget, failed checks -> Needs you with the reason | Half-wired | Fixed | yes | run |
| 1.15 | 12. Needs you -> the person answers -> the lead runs again with the answer | Wired | Wired |  | run |
| 1.16 | 13. Approval card for a lead's tool call -> deck, pane, task chat -> answered -> run resumes | Half-wired | Fixed | yes | run |
| 1.17 | 14. Token accounting on cards and board; what a local model run shows | Half-wired | Fixed | yes | run |
| 1.18 | 15. Durable across restarts: a goal that is Working when the server restarts | Half-wired | Fixed |  | run |
| 1.19 | 16. The lead breaks the goal into tasks and delegates (fleet) | Half-wired | Fixed | yes | run |
| 1.20 | 17. A doing model per task or agent, separate from the talk model | Missing | Open |  | read |
| 1.21 | 18. Stop a running goal, or run it again while it reads Working | Missing | Fixed |  | run |

**1.1 1. Goal stated in Apollo chat makes a task (talk model calls `apollo` create_task)** (half-wired)

- Control: static/js/apolloView.js:128 (forces Agent mode); static/js/chat.js:3430 (mode sent)
- Route: routes/chat_routes.py:3812 (pinned_tools=frame.TOOLS) -> src/tool_execution.py:1809 -> src/apollo/tool.py:80
- Engine: src/apollo/tool.py:172 (start_run -> run_task_now force)
- Back to the board: static/js/apolloDeck.js:565 (rail poll, 5s)
- Gap: Nothing server-side makes the task: it exists only if the talk model calls `apollo`. The pin is capped by route denials: routes/chat_routes.py:2523-2542 withholds `apollo` on any turn matching the web-intent regex at :1970 (search, web, online, latest, current, today, news, rate), so those goals cannot create a task. `fleet` in frame.TOOLS is always denied at :2488.
- Fix the trace proposed: routes/chat_routes.py chat_stream: when _apollo_frame is set, leave `apollo` out of the web-intent deny set (:2541); and when an Apollo turn ends with no `apollo` call on a goal-shaped message, call tasks.create + runs.prepare + tool.start_run server-side (or force tool_choice to `apollo`).
- Now: Partly. `apollo` is no longer withheld on web-worded turns in Apollo's own chat. A goal said in chat is still a task only if the model calls the tool.

**1.2 2. Goal stated by voice (Call)** (half-wired)

- Control: static/js/apolloPane.js:172 (Call, in the pane only)
- Route: static/js/voiceCall.js:1192 -> static/js/chat.js:2515 (sendSpokenTurn) -> same /api/chat_stream turn as row 1
- Engine: src/apollo/tool.py:80 (only if the model calls it)
- Back to the board: static/js/apolloDeck.js:565
- Gap: Speech becomes an ordinary typed turn in the open Apollo chat, so it has row 1's break exactly: no task unless the model calls `apollo`, and the web-intent words remove the tool. Also needs speech-to-text set up (voiceCall.js:95).
- Fix the trace proposed: Same fix as row 1; no voice-specific change needed.
- Now: Partly. Same as row 1.1: speech arrives as a typed turn.

**1.3 3. New goal form -> POST /api/apollo/tasks -> lead written -> run prepared -> run started** (wired)

- Control: static/js/apolloDeck.js:178 (form submit, 'Start it')
- Route: routes/apollo_routes.py:242 -> src/apollo/tasks.py:68 -> src/apollo/goal_lead.py:201
- Engine: src/apollo/runs.py:155 (prepare) -> src/apollo/tool.py:181 -> src/task_scheduler.py:9275 -> :6066 -> :6703 (stream_agent_loop)
- Back to the board: static/js/apolloDeck.js:191 (toast, then openGoal)

**1.4 4. Apollo's one-line reply and the goal card (title, lead role name, plan, state)** (half-wired)

- Control: static/js/apolloDeck.js:140 (_card); :472 (_drawGoal)
- Route: routes/apollo_routes.py:228 (list; lead_name added at :214)
- Engine: src/apollo/goal_lead.py:158 (role_name: 'Ops lead', 'Research lead')
- Back to the board: static/js/apolloDeck.js:150 (card meta); :191 (toast)
- Gap: Title, short lead name and state are drawn. From the form the 'on it' line is only a toast: the create route never calls chat.post_line. From chat it is whatever the model says. The card shows on the rail by poll, not as a row under the message. Its Plan is just the goal (row 8). The pane's task view shows the raw id goal-<hex> (static/js/apolloPane.js:757).
- Fix the trace proposed: routes/apollo_routes.py create_task: after start_run, chat.post_line(session_manager, owner, 'On it: <title>, led by <lead_name>.', {apollo_task_id}). static/js/apolloPane.js:757: use task.lead_name.
- Now: Fixed. The form posts Apollo's "On it" line into the chat, that line carries the goal's row (state, lead, how far the plan has got; one press opens it), the board's Plan is the lead's own, and the pane names the lead by name. A goal the model makes in chat is still answered in the model's own words.

**1.5 5a. Lead written per goal: never in the roster, short role name** (wired)

- Control: none (automatic on create)
- Route: src/apollo/tasks.py:106
- Engine: src/apollo/goal_lead.py:201 (write to <data>/apollo_goal_leads/...); src/agents/catalogue.py:127 (get_agent resolves it, catalogue() never lists it)
- Back to the board: routes/apollo_routes.py:224 (lead_name)
- Note: Works. Side effect: each goal still makes an AgentHire (trial), a ScheduledTask and a '[Task] <goal title>' chat (src/apollo/runs.py:209); routes/agent_routes.py:204-213 lists every AgentHire of the owner, so goal leads likely show in Agents as hires with no manifest.

**1.6 5b. The written lead's default kit, and whether it can act on the workstation** (half-wired)

- Control: static/js/apolloDeck.js:186 (form sends no tools)
- Route: routes/apollo_routes.py:33 (TaskIn has no lead/tools field)
- Engine: src/apollo/goal_lead.py:47 (DEFAULT_TOOLS) ; src/agents/runtime.py:355 (adds fleet)
- Back to the board: none
- Gap: Default kit is web_search, web_fetch, read_file, ls, update_plan, plus fleet. No bash, write_file, edit_file, python, computer or browser, so a form goal can never run a command or write a file; a chat goal can only if the talk model lists lead.tools. Delegates are cut to the parent's kit (src/apollo/fleet.py:131), so the whole team is read-only. Every non-read effect is 'ask' (goal_lead.py:118), including web_fetch's network_egress.
- Fix the trace proposed: src/apollo/goal_lead.py: add bash, write_file, edit_file, glob, grep (and computer when the workstation routes tools) to DEFAULT_TOOLS; add network_egress to ALLOWED_EFFECTS; allow execute_code/write_workspace when the run is routed to the person's workstation. Accept `lead` on TaskIn.
- Now: Fixed. A written lead holds bash, write_file, edit_file, grep, glob and computer, so its teammates can too. Its work runs unasked only inside the person's own workstation.

**1.7 6. Endpoint and model of the lead run; no model on the Apollo chat; no model anywhere** (wired)

- Control: none (follows the Apollo chat's model picker)
- Route: src/apollo/runs.py:168 (apollos_model :76, _run_on :100)
- Engine: src/task_scheduler.py:6083 -> :6088 -> :9034 (_usable_route; chain at :9058; NoUsableModel at :9063)
- Back to the board: src/task_scheduler.py:4849 -> src/apollo/runs.py:111 (Needs you with the reason) -> static/js/apolloDeck.js:501

**1.8 7. Tokens through the model within seconds: every gate, defer, queue and cap** (half-wired)

- Control: static/js/apolloDeck.js:171 (Start it); :496 (Run again)
- Route: src/apollo/tool.py:172
- Engine: src/task_scheduler.py:9267-9276 (forced: spawned, returns True) -> :3616 (no idle or slot wait) -> :4344 -> :6066 -> :6703; src/llm_core.py:142 (one lock for local calls, foreground)
- Back to the board: none until report_landed or report_failed
- Gap: A forced run waits for nothing, but every gate that stops it leaves the goal Working (set at src/apollo/runs.py:223 before any run): agents_paused -> skipped (src/agents/runtime.py:287, scheduler :4582); agents_max_concurrent, default 2 install-wide (:289) -> TaskDeferred deletes the run, sets next_run +120s (:4417), and the tick re-runs it as background (:3404), idle-gated while the page is open; runs_per_day (:308); Tools switch (:4058); paused hire (:4008). None calls report_failed.
- Fix the trace proposed: src/task_scheduler.py _execute_task_locked: in the TaskNoop and TaskDeferred handlers and the 'no longer active' / switched-off returns, call src.apollo.runs.report_failed(db, task.id, reason, post=self._post_to_apollo); for a deferred Apollo run re-start it with run_task_now(force=True, started_by=person) instead of next_run.
- Now: Fixed. Every way a run lets go is settled a moment later (`runs.settle`): the goal says why and asks, or says it is waiting for room and starts when a slot frees.

**1.9 8. The lead plans on the model; where a plan is stored; what the board's Plan draws** (half-wired)

- Control: none (the lead's update_plan call)
- Route: src/agent_tools/interaction_tools.py:132 (update_plan)
- Engine: src/agent_loop.py:12655 (yields plan_update) -> dropped at src/task_scheduler.py:6716-6727 (only delta and tool_* events are read)
- Back to the board: static/js/apolloDeckModel.js:47 (planSteps = team.members from src/apollo/fleet.py:241)
- Gap: A lead's plan is stored nowhere: ApolloTask has no plan column (core/database.py:2065-2087), update_plan has no effect without an active plan, and its plan_update event is discarded by the scheduler. The lead's prompt (src/apollo/runs.py:228) never asks for a plan. The board's Plan is the goal plus its delegate child tasks, so until the model calls fleet delegate the plan is the goal's title.
- Fix the trace proposed: Add ApolloTask.plan (Text). src/task_scheduler.py _run_agent_loop: on type == 'plan_update' save it to the hire's Apollo task, and bind an ActivePlan for Apollo runs. runs.apollo_brief: 'first call update_plan with a checklist'. fleet.team returns plan; apolloDeckModel.planSteps draws its items.
- Now: Fixed. The plan is kept as the lead writes and ticks it (`ApolloProgress`), the lead is told to write it first, and the board and the pane draw it as ticks with "n of m done".

**1.10 9. Live progress while a run is working (tokens, steps, tool calls)** (half-wired)

- Control: static/js/apolloDeck.js:531 ('On it now'); static/js/apolloTaskChat.js:171
- Route: routes/apollo_routes.py:332 (/team); :340 (/chat)
- Engine: src/task_scheduler.py:6718 (_record_run_step, in memory; written to TaskRun.steps only at the end, :4355)
- Back to the board: none
- Gap: Steps are recorded but no /api/apollo route returns them and no Apollo script reads the runs API. The lead's chat gets its two messages only when the run ends (src/task_scheduler.py:4360), so it reads 'Nothing here yet'. No token count exists (row 14). During a run the board shows only 'Working' and a fixed next step, which is the reported symptom even when the model is busy.
- Fix the trace proposed: Add GET /api/apollo/tasks/{id}/run in routes/apollo_routes.py returning {status, steps: scheduler.run_steps(run_id), tokens}; draw it in apolloDeck._drawGoal under 'On it now' and in the pane's task view.
- Now: Fixed. On it now follows whoever is working, the lead or the teammate it handed the work to: what it is saying, its last steps in plain words, and tokens, read between the deck's polls.

**1.11 10a. Run end: report_landed -> Done or Needs you, outcome line** (wired)

- Control: none
- Route: src/task_scheduler.py:6349 -> src/apollo/runs.py:309
- Engine: src/apollo/runs.py:347-368; src/apollo/fleet.py:298 (landed)
- Back to the board: static/js/apolloDeck.js:506 (Outcome); static/js/apolloDeckModel.js:41 (card line)
- Note: Chain holds. Caveat: a written lead delivers only 'an answer', which passes on any non-empty text (src/agents/runtime.py:499-508), and a failed loop falls back to a tool-less single call (src/task_scheduler.py:6253-6273), so a run that did nothing still lands as Done.

**1.12 10b. Run end: one line in Apollo's chat** (half-wired)

- Control: none
- Route: src/task_scheduler.py:6385 -> src/apollo/chat.py:107 (post_line)
- Engine: src/apollo/chat.py:121 (session_manager.add_message)
- Back to the board: none (no reload of the open thread)
- Gap: The line is saved to the Apollo chat's history, but nothing in the browser re-reads the open thread: apolloDeck.js and chat.js never poll /api/history, and assistant.js:392 hard-reloads the page for check-ins. The person sees it only after reloading. It always goes to the main chat (chat.py:98), even for a goal in a space.
- Fix the trace proposed: static/js/apolloDeck.js refresh: when a goal's state changes, fetch /api/history for the Apollo session and append assistant lines whose metadata.source is 'apollo'. chat.post_line: post to spaces.chat_for(task.space_id).
- Now: Fixed. The line goes to the chat of the goal's space and is drawn in the open thread on the deck's next poll, with no reload.

**1.13 10c. Run end: Outputs (files, commits, PRs, documents, screenshots)** (half-wired)

- Control: static/js/apolloPane.js:407 (_outputsSection)
- Route: none
- Engine: src/agents/runtime.py:737 (record_report keeps an AgentRunReport)
- Back to the board: static/js/apolloPaneModel.js:47 (outputs = each done task's outcome line)
- Gap: Outputs is the outcome sentence of finished tasks and nothing else. The run report is kept but no /api/apollo route or Apollo script reads it, and nothing records files, commits, PRs or screenshots a run made.
- Fix the trace proposed: routes/apollo_routes.py get_task: add the latest AgentRunReport for task.hire_id; apolloPane._outputsSection lists what it made, each opening in place.
- Now: Open.

**1.14 11. Run failure, never started, over budget, failed checks -> Needs you with the reason** (half-wired)

- Control: static/js/apolloDeck.js:501 (Needs your answer)
- Route: src/task_scheduler.py:4849 (report_failed); routes/apollo_routes.py:264 (_not_started)
- Engine: src/apollo/runs.py:111, :138, :185-196, :341
- Back to the board: static/js/apolloDeck.js:422 (Needs you list)
- Gap: Wired only for an exception raised in the executor, failed checks, and a scheduler that refuses the start. Not wired: the lead's own 20-minute timeout (src/apollo/goal_lead.py:179; handler :4361 does not raise), denied or lapsed approval (:5897), Stop (:4439), skipped or deferred (:4582, :4417), restart (:2841). Each leaves the goal Working, and the board hides Run again while Working (static/js/apolloPaneModel.js:93). Over budget never fires (row 14).
- Fix the trace proposed: src/task_scheduler.py _execute_task_locked: one call at every terminal branch to a new src.apollo.runs.run_ended(db, task_id, status, reason) that sets needs_you when the Apollo task is still working and the run did not succeed or park. apolloPaneModel.runVerb: offer Run again when no run is active.
- Now: Fixed. Timeout, deny, lapse, stop, skip, defer, restart, a model that answered nothing and an endpoint error all leave the goal asking with the reason. Over budget now fires because spend moves.

**1.15 12. Needs you -> the person answers -> the lead runs again with the answer** (wired)

- Control: static/js/apolloDeck.js:358 (_answerBox); static/js/apolloPane.js:202
- Route: routes/apollo_routes.py:325 -> src/apollo/tasks.py:235
- Engine: routes/apollo_routes.py:299 -> src/apollo/runs.py:155 -> src/apollo/tool.py:172; the answer reaches the lead at src/apollo/runs.py:264
- Back to the board: static/js/apolloDeck.js:376 (toast) and the poll
- Note: Chain holds. One case breaks: after a failed-checks run the hire is parked (src/task_scheduler.py:6358 -> src/agents/hires.py:671 pauses its task) and prepare reuses it without switching it on (runs.py:201-207), so 'Run it again' is skipped at scheduler :4008 and the goal sticks on Working.

**1.16 13. Approval card for a lead's tool call -> deck, pane, task chat -> answered -> run resumes** (half-wired)

- Control: static/js/apolloDeck.js:388 (_approvalRow); static/js/apolloPane.js:223
- Route: routes/apollo_routes.py:366 -> src/apollo/chat.py:126; answer: routes/task/task_routes.py:1154
- Engine: src/task_scheduler.py:6790 (TaskWaiting) -> :5935 (park) -> :5180 (answer_question) -> :5234 (resume)
- Back to the board: static/js/apolloDeck.js:422
- Gap: Deck and pane show it and Allow resumes the run. Breaks: the task chat never shows a parked run's card (it reads tool_events from chat history, static/js/apolloPaneModel.js:189, which a scheduled run does not write); Deny or a lapsed card ends the run by returning 'error' (:5897), so the goal stays Working with no run; while parked the goal still reads Working (src/apollo/tasks.py:275).
- Fix the trace proposed: src/task_scheduler.py _run_plain_prompt deny/lapse branch: call src.apollo.runs.report_failed(db, task.id, verdict.sentence, post=self._post_to_apollo). static/js/apolloTaskChat.js refresh: also read /api/apollo/approvals for this task.
- Now: Fixed. A parked run reads "Waiting for your OK" on the board and in the pane. The card says who asks, to do what, and shows the exact command, in the deck, the pane's list and the goal's own view. Deny or a lapsed card ends the run with the goal asking. An answered card's notice is withdrawn, so it is not offered again on the next page. The lead's chat window itself still does not draw the card.

**1.17 14. Token accounting on cards and board; what a local model run shows** (half-wired)

- Control: static/js/apolloDeck.js:492 (budgetLine); static/js/apolloDeckModel.js:40 (card spend)
- Route: routes/apollo_routes.py:238 (spent_tokens via src/apollo/tasks.py:294)
- Engine: src/apollo/runs.py:332 (run_tokens, :276) ; src/apollo/budget.py:103
- Back to the board: static/js/apolloPaneModel.js:65
- Gap: run_tokens sums Event rows by the TaskRun id, but token rows are written only by routes/chat_helpers.py:1296, called only from chat_routes, under the chat turn's own id (src/events.py:226, :483). The scheduler drops the loop's metrics event (src/agent_loop.py:13367; src/task_scheduler.py:6716). So every lead run counts 0, spent_tokens never moves on paid models either, and budgets never bind. Local runs show '0 of 2M tokens on paid models'; no surface counts local tokens.
- Fix the trace proposed: src/task_scheduler.py _run_agent_loop: on type == 'metrics' add input+output tokens to the run's slot and pass them to report_landed in place of run_tokens. Add ApolloTask.used_tokens (all models), return it in tasks.to_dict, and show it in apolloDeckModel.cardOf and budgetLine.
- Now: Fixed. Tokens are counted as the run goes on any model and shown on the board and in the pane ("9.3k tokens so far"). Only a paid model is charged to the budget.

**1.18 15. Durable across restarts: a goal that is Working when the server restarts** (half-wired)

- Control: none
- Route: src/task_scheduler.py:2841 (_sweep_runs_left_by_a_restart)
- Engine: src/task_scheduler.py:2869-2884 (running lead run marked aborted; only webhook or event runs are kept, :2939)
- Back to the board: none
- Gap: The goal, its hire, fleet links and lead file survive in SQLite and the data folder. The run does not: it is aborted and nothing touches the ApolloTask, so the goal reads Working for ever, no line is posted, a parent waiting on children never restarts, and the board offers no Run again. A parked approval lapses with the old process and ends the same way.
- Fix the trace proposed: Add src.apollo.runs.after_restart(db), called after the sweep: for each ApolloTask in working whose hire has no queued, running or waiting TaskRun, prepare and start_run again (or report_failed 'Pantheon restarted').
- Now: Fixed. Working goals are settled when the scheduler starts.

**1.19 16. The lead breaks the goal into tasks and delegates (fleet)** (half-wired)

- Control: none (the lead's fleet call)
- Route: src/agents/runtime.py:355 (fleet added to the kit) -> src/apollo/fleet_tool.py:74
- Engine: src/apollo/fleet.py:175 (hand_off) -> src/apollo/runs.py:155 -> src/apollo/tool.py:172
- Back to the board: static/js/apolloDeckModel.js:47 and :57 (plan steps, handoffs); src/apollo/task chain reruns the parent at src/apollo/fleet.py:402
- Gap: Child task, run, report-up and parent re-run all connect, but only if the lead model chooses to call fleet; no server rule breaks a goal down. A delegate is cut to the lead's kit (fleet.py:131), read-only by default, so it cannot work on the workstation either. A third agent run at once is deferred into idle-gated background (row 7).
- Fix the trace proposed: Rows 5b and 7 fixes; and in src/apollo/runs.py apollo_brief tell the lead to delegate each plan step it cannot do with its own kit.
- Now: Fixed. Kit and brief fixed; run live and in the suite. Whether to hand work on is still the lead model's call.

**1.20 17. A doing model per task or agent, separate from the talk model** (missing)

- Control: none
- Route: none (routes/apollo_routes.py:33 TaskIn and src/tool_schemas.py:370-378 have no model field)
- Engine: src/apollo/runs.py:106 (a written lead is always put on the Apollo chat's model)
- Back to the board: none
- Gap: Part 1 asks for two roles and for the lead to route desktop and phone work to a capable model. A goal's lead and every written delegate run on whatever model the Apollo chat is on; nothing lets a goal, a lead or a delegate name another.
- Fix the trace proposed: Add endpoint_url/model to ApolloTask, TaskIn, the create_task schema and fleet delegate's `lead`; src/apollo/runs.py _run_on prefers the task's own.
- Now: Open.

**1.21 18. Stop a running goal, or run it again while it reads Working** (missing)

- Control: none (static/js/apolloPaneModel.js:93 returns no verb for a Working goal with a hire)
- Route: routes/apollo_routes.py:320 (start exists; no stop route)
- Engine: none
- Back to the board: none
- Gap: The board and pane have no Stop for a lead's run and no Run again while a goal is Working, so every stuck-Working case in rows 7, 11, 13 and 15 cannot be recovered from Apollo's page.
- Fix the trace proposed: Add POST /api/apollo/tasks/{id}/stop calling scheduler.stop_task for the hire's task then runs.report_failed; show Stop while a run is active and Run again otherwise.
- Now: Fixed. Stop is on the board and in the pane while anyone on the goal works and reaches every run on it. Run again and Mark done are there when the goal asks. A done goal offers neither: the server refuses to run a done goal again.

Notes from the trace of this area: Read-only audit of a frozen checkout of dev at cbdd32a; nothing was run, so every finding is from reading the code. The reported symptom is explained without the model failing: pressing go does reach stream_agent_loop on the happy path (forced, person-started, no idle or slot wait), but (a) the board has no live view of the run and no token count for local models, and token accounting is broken for all models (row 14), so it reads Working with 0 tokens; (b) the Plan section draws only the goal and its delegate tasks, and a lead's update_plan output is thrown away (row 8); (c) the default lead kit is read-only and delegates are capped to it, so nothing can be done on the workstation (rows 5b, 16). Separately, the goal's state is set to Working before any run exists, and only two scheduler branches ever tell the goal a run ended (report_landed at src/task_scheduler.py:6349, report_failed at :4849); every other ending (skip, defer, timeout, deny, stop, restart) leaves it Working. One hook at the end of _execute_task_locked would close rows 7, 11, 13 and 15 together. Unverified, low confidence: a lead run started from the `apollo` tool is spawned with asyncio.create_task inside the chat turn (src/task_scheduler.py:9275), so it may inherit that turn's context variables.

## 2. The fleet: delegate, ask, review, report, escalate

| # | Feature | At cbdd32a | Now | Blocks a goal | Checked |
|---|---|---|---|---|---|
| 2.1 | 1a. A lead gets the `fleet` tool and is told how to use it (FLEET_LINES) | Wired | Wired |  | run |
| 2.2 | 1b. The roster action | Half-wired | Fixed | yes | run |
| 2.3 | 2. delegate -> a child Apollo task with its own lead, run and task chat; the parent waits | Half-wired | Fixed | yes | run |
| 2.4 | 3. ask (a delegation whose job is an answer) | Half-wired | Fixed |  | run |
| 2.5 | 4. review by another agent or the person; no agent approves its own work; review rounds | Half-wired | Partly |  | run |
| 2.6 | 5. report up -> the parent runs again with its children's reports, as untrusted data | Wired | Wired |  | run |
| 2.7 | 6. escalate -> Needs you -> a card for the person | Half-wired | Partly |  | run |
| 2.8 | 7. Typed, logged messages between agents (ApolloMessage) on the board (Handoffs) and the pane (Team) | Wired | Wired |  | run |
| 2.9 | 8a. Guardrails: depth limit, cycle detection, max children | Wired | Wired |  | run |
| 2.10 | 8b. Narrowing: a delegate never gets more tools than its delegator, when the root lead holds only the reading kit | Half-wired | Fixed | yes | run |
| 2.11 | 8c. Approval gates follow work down the chain; another agent's message is data, not an order | Wired | Wired |  | run |
| 2.12 | 9a. Budget per goal, set by the person under an admin cap | Half-wired | Open |  | read |
| 2.13 | 9b. Spend is charged to the goal on API-billed models; a child charges the goal | Half-wired | Fixed | yes | run |
| 2.14 | 9c. Local models run uncapped | Wired | Wired |  | read |
| 2.15 | 9d. The admin concurrent-helpers limit (agents_max_concurrent) with a parent and child that must both run | Half-wired | Partly | yes | run |
| 2.16 | 10. Starting the fleet's next runs after a report lands (start callbacks, _start_apollo_after and its wait) | Half-wired | Fixed |  | run |
| 2.17 | 11a. Summon a roster agent by @ name into a chat | Half-wired | Open |  | read |
| 2.18 | 11b. Summon a roster agent by @ name into a goal | Missing | Open |  | read |
| 2.19 | 12a. Spawn a temporary agent for a single job that is never saved | Wired | Wired |  | read |
| 2.20 | 12b. Persist a spawned agent only when the person or an admin chooses to | Missing | Open |  | read |
| 2.21 | 13. Agents sit in departments and teams; does Apollo or a lead use teams when staffing | Half-wired | Open |  | read |
| 2.22 | 14a. Roster gap: propose_agent -> research and draft -> lint -> proof run for a fit badge | Half-wired | Open |  | read |
| 2.23 | 14b. An admin approves -> published platform-wide, versioned, one-click rollback | Wired | Wired |  | read |
| 2.24 | 15. The person can talk to any agent on the goal directly (a task chat per delegate) | Wired | Wired |  | read |
| 2.25 | 16. The plan on the board (Part 1: 'the plan as checkable steps') | Half-wired | Fixed | yes | run |
| 2.26 | 17. A saved roster agent as a delegate (hire inputs and its delivery contract) | Half-wired | Fixed |  | run |

**2.1 1a. A lead gets the `fleet` tool and is told how to use it (FLEET_LINES)** (wired)

- Control: none (server adds it when a lead's run is planned: src/agents/runtime.py:355)
- Route: src/tool_execution.py:1816 -> src/agent_tools/__init__.py:81 -> src/apollo/fleet_tool.py:121
- Engine: src/apollo/runs.py:266-269 (FLEET_LINES put above the runbook), src/apollo/fleet.py:445-478 (plan_parts: only when depth < 3 and not a reviewer), src/task_scheduler.py:6069 (allowed_tools)
- Back to the board: none for the person; the lead sees the tool (src/tool_schemas.py:398) and the lines in its system prompt
- Note: Wired. Caveats: the text-protocol tool line (src/agent_loop.py:1858) lists roster\|delegate\|ask\|escalate and omits propose_agent; a depth-3 delegate and a reviewer get no fleet tool at all, so they cannot escalate.

**2.2 1b. The roster action** (half-wired)

- Control: none (the lead's tool call)
- Route: src/apollo/fleet_tool.py:67-73
- Engine: src/apollo/fleet_tool.py:58 -> src/apollo/lead.py:25 (word match on name/tagline/section, then fit badge)
- Back to the board: src/apollo/fleet_tool.py:73 (answer to the model only)
- Gap: Every fleet action's result is classed EXTERNAL_UNTRUSTED (src/tool_capabilities.py:1676-1689), so a successful roster arms the post-external gate and the delegate that follows is held for the person's yes; roster itself (read_private) is held after any read_file/ls/web_search (src/tool_capabilities.py:1930-1942). Confirmed by evaluating ToolRunSecurityContext.decision_for at the default rung. Also the fit badge is for the scheduled-work model (src/agents/fit.py:100), not the model the goal runs on (src/apollo/runs.py:76).
- Fix the trace proposed: Same as row 2: give fleet its own entry in _ACTION_CAPABILITIES (src/tool_capabilities.py) with SYSTEM result integrity; pass apollos_model's model to lead.candidates.
- Now: Fixed. Hand-offs no longer arm or trip the gate. The fit badge still reads the scheduled-work model.

**2.3 2. delegate -> a child Apollo task with its own lead, run and task chat; the parent waits** (half-wired)

- Control: none (the lead's tool call; schema src/tool_schemas.py:398)
- Route: src/apollo/fleet_tool.py:74-88
- Engine: src/apollo/fleet.py:175-222 (hand_off: child task, ApolloFleetLink, parent -> waiting) -> src/apollo/runs.py:155 (prepare: trial hire) -> src/apollo/tool.py:172 (start_run) -> src/task_scheduler.py:9192 -> src/agents/runtime.py:275
- Back to the board: static/js/apolloDeck.js:516-546 (Plan rows, Handoffs), static/js/apolloPane.js:705-737 (Team)
- Gap: Happens only if the lead's model calls fleet; no server rule staffs a goal. With default settings the call is held: after fleet roster (which FLEET_LINES says to do first), or any read_file/ls/web_search, or a first delegate, the next fleet delegate (write_private) parks the lead's run on an approval card 'allow fleet?' (src/tool_capabilities.py:1676-1689, 1930-1942). If start_run answers False the child stays Working with no run (src/apollo/fleet_tool.py:133-135).
- Fix the trace proposed: In src/tool_capabilities.py add fleet to _ACTION_CAPABILITIES with SYSTEM result integrity and let a hired Apollo lead's fleet calls pass the post-external gate (mark the child's brief untrusted in runs.apollo_plan_parts when the delegator's run was tainted); in fleet_tool.fleet call runs.did_not_start when start_run fails.
- Now: Fixed. A hand-off no longer parks on a card, and a teammate whose run cannot start says so on its task.

**2.4 3. ask (a delegation whose job is an answer)** (half-wired)

- Control: none (the lead's tool call)
- Route: src/apollo/fleet_tool.py:74-79
- Engine: src/apollo/fleet.py:175 (via='ask'), src/apollo/fleet.py:476-477 (child told its report is the answer)
- Back to the board: static/js/apolloDeck.js:537 (Handoffs: 'asked'); the answer returns as a report to the parent's next run (src/apollo/fleet.py:466)
- Gap: Same gate as delegate (held for approval after roster or any read). It is a whole child task: the asker must end its run and is run again with the answer. The brief names the asker by id (goal-...) not name (src/apollo/fleet_tool.py:66,77).
- Fix the trace proposed: Same gate fix as row 2; use chat.lead_name for `me` in the brief.
- Now: Fixed. No card, and the asker is named by its name.

**2.5 4. review by another agent or the person; no agent approves its own work; review rounds** (half-wired)

- Control: static/js/apolloDeck.js:423-429 and static/js/apolloPane.js:762-766 (answer box for a person's review); none for an agent review (review_by on the lead's delegate call)
- Route: routes/apollo_routes.py:325 (answer) -> src/apollo/tasks.py:243
- Engine: src/apollo/fleet.py:197-198 (self-review refused), :329-361 (_to_review), :282-287 (verdict_of), :386-401 (2 rounds then the person), :421-440 (answered)
- Back to the board: static/js/apolloDeck.js:423 (Needs you), :537 (Handoffs 'sent for review to')
- Gap: The reviewer never receives the work: _to_review logs the report as kind 'review' on the reviewed task (src/apollo/fleet.py:358) while the reviewer's run reads only kind 'report' on its own task (:265) and its brief holds only the title and brief (:350-352). Review happens only if the model passes review_by; the root lead's own report is never reviewed (:370). The verdict is parsed from prose (:286). A person's change request is overwritten before the lead reads it (src/apollo/runs.py:223 vs :264).
- Fix the trace proposed: In fleet._to_review hand the report to the reviewer (log a 'report' message on rv, which plan_parts already wraps as untrusted); in runs.prepare keep a next_step that starts 'You answered' or 'You asked for changes'.
- Now: Partly. The reviewer is handed the work, and a change request from the person reaches the lead. The verdict is still read from prose, and a root lead's own report is not reviewed.

**2.6 5. report up -> the parent runs again with its children's reports, as untrusted data** (wired)

- Control: none (a child's run ending: src/task_scheduler.py:6350)
- Route: src/apollo/runs.py:309 (report_landed)
- Engine: src/apollo/fleet.py:298 (landed) -> :364-406 (_done: log 'report' on parent, start parent when all children done) -> src/apollo/runs.py:370 (prepare_all) -> src/task_scheduler.py:6368; src/apollo/fleet.py:462-467 (untrusted_context_message, mark_seen)
- Back to the board: static/js/apolloDeck.js:537 (Handoffs 'reported to'); Apollo's chat gets a line only for the goal itself (src/apollo/runs.py:361-366)
- Note: Wired. Caveats: the reports arm the gate, so every fleet call in the re-run needs the person's yes; reports are marked seen at plan time (src/apollo/fleet.py:467), so a re-run that then fails loses them; _done starts the parent on state 'waiting', which hand_off sets while the parent's first run is still going (src/apollo/fleet.py:220, :402), so a fast child can start a second overlapping run of the same lead.

**2.7 6. escalate -> Needs you -> a card for the person** (half-wired)

- Control: none (the lead's tool call); the person answers at static/js/apolloDeck.js:428 or static/js/apolloPane.js:765
- Route: src/apollo/fleet_tool.py:89-92; answer: routes/apollo_routes.py:325
- Engine: src/apollo/fleet.py:225-232 (log + needs_you) -> src/apollo/runs.py:349-354 (line) -> src/apollo/chat.py:107; answer: src/apollo/tasks.py:235-250 -> routes/apollo_routes.py:286-318 -> src/apollo/runs.py:155
- Back to the board: static/js/apolloDeck.js:423-429 (Needs you row with the question), one line in Apollo's chat
- Gap: The person's answer never reaches the lead: tasks.answer stores it in next_step (src/apollo/tasks.py:248), then runs.prepare overwrites next_step with '<lead> is on it.' (src/apollo/runs.py:223) before apollo_plan_parts reads it (src/apollo/runs.py:264), so the lead runs again with the old brief. Escalate is also held for approval after any read (same gate as row 2), and depth-3 delegates and reviewers have no fleet tool to escalate with (src/apollo/fleet.py:471-472).
- Fix the trace proposed: In runs.prepare do not replace a next_step that starts with 'You answered' or 'You asked for changes' (or store the answer as an ApolloMessage that apollo_plan_parts adds as own context).
- Now: Partly. The person's answer is kept until a run of the lead has reported, and escalating needs no yes first. A reviewer, and an agent at the bottom of the chain, still cannot escalate.

**2.8 7. Typed, logged messages between agents (ApolloMessage) on the board (Handoffs) and the pane (Team)** (wired)

- Control: static/js/apolloDeck.js:581-595 (open a goal), static/js/apolloPane.js:739-743 (open a task)
- Route: routes/apollo_routes.py:332 (GET /tasks/{id}/team)
- Engine: src/apollo/fleet.py:86-96 (log; kinds ask, delegate, review, report, escalate, gap), :241-258 (team)
- Back to the board: static/js/apolloDeck.js:537-545 (Handoffs), static/js/apolloPane.js:731-734 (Team log, last 8), static/js/apolloPaneModel.js:365
- Note: Wired. Caveat: only the first line (140 characters) of a message is drawn and no control opens the full body.

**2.9 8a. Guardrails: depth limit, cycle detection, max children** (wired)

- Control: none
- Route: src/apollo/fleet_tool.py:78
- Engine: src/apollo/fleet.py:161-172 (3 deep, agent already in chain refused, 8 open children), :201
- Back to the board: src/apollo/fleet_tool.py:114-116 (the refusal sentence goes to the lead; the person sees nothing)

**2.10 8b. Narrowing: a delegate never gets more tools than its delegator, when the root lead holds only the reading kit** (half-wired)

- Control: static/js/apolloDeck.js:184-187 (New goal sends title and brief only)
- Route: routes/apollo_routes.py:242-256 (TaskIn has no lead spec, :33-41)
- Engine: src/apollo/goal_lead.py:47, :99-110 (default kit web_search, web_fetch, read_file, ls, update_plan) -> src/apollo/fleet.py:139-152, :202, :216-218 (ceiling) -> src/agents/runtime.py:353-354 (narrow)
- Back to the board: none (nothing on the board says what an agent may use)
- Gap: A goal made from the board gets a root lead with the reading kit, so every delegate, saved or written, is cut to at most those five tools: no agent on the goal can run a shell, write a file or use the computer. Other tools exist only if Apollo's chat model names them in lead.tools (src/apollo/tool.py:83; the schema lists no names), and then each is 'ask' (src/apollo/goal_lead.py:113-119), so every bash call raises a card.
- Fix the trace proposed: In src/apollo/goal_lead.py give a root lead the person's working kit by default (bash, write_file, edit_file, computer when workstation_access.may_use), with workspace effects allowed rather than ask; keep narrowing below it.
- Now: Fixed. The root lead holds the working kit, so its team can.

**2.11 8c. Approval gates follow work down the chain; another agent's message is data, not an order** (wired)

- Control: static/js/apolloDeck.js:422 (approval rows in Needs you)
- Route: routes/apollo_routes.py:366 (GET /approvals)
- Engine: src/apollo/fleet.py:124-136 (child takes every ancestor's never and ask), src/agents/runtime.py:354, src/apollo/fleet.py:466 (a report is untrusted and arms the gate), src/apollo/chat.py:126
- Back to the board: static/js/apolloDeck.js:410-431
- Note: Wired. Caveats: the gate is wider than Part 1 asks (delegation, roster and escalate stay inside Pantheon and are still held after a report or any read); in its task chat a delegate is summoned with its whole manifest kit, not its ceiling (static/js/apolloTaskChat.js:278 -> src/agents/summon.py:115).

**2.12 9a. Budget per goal, set by the person under an admin cap** (half-wired)

- Control: static/js/apolloPane.js:670-693 (Set budget, in the pane's task view)
- Route: routes/apollo_routes.py:279 (PATCH /tasks/{id})
- Engine: src/apollo/tasks.py:199 -> src/apollo/budget.py:55-71; enforced at start only: src/apollo/runs.py:185-196
- Back to the board: static/js/apolloPane.js:672, static/js/apolloDeck.js:492 (budgetLine)
- Gap: The admin cap apollo_goal_token_cap exists only as a setting (src/settings.py:843); no control in static/ sets it. The New goal form has no budget field. The cap is checked only when a run starts, never during one.
- Fix the trace proposed: Add the cap input beside 'Most agent runs at once' in static/js/agentsSettings.js.
- Now: Open.

**2.13 9b. Spend is charged to the goal on API-billed models; a child charges the goal** (half-wired)

- Control: none
- Route: src/apollo/runs.py:332-336 (report_landed charges the task and the root)
- Engine: src/apollo/runs.py:276-284 (run_tokens sums Event rows where Event.run_id == the TaskRun id)
- Back to the board: static/js/apolloDeck.js:492, static/js/apolloDeckModel.js:36-40, :88-93
- Gap: Event.run_id is the chat turn's context id (src/events.py:214, :259, :483), set only by mark_turn_start from routes/chat_routes.py:86; it is never the scheduler's TaskRun id (src/task_scheduler.py:3474), so run_tokens always answers 0. No goal is ever charged, the cap never stops a run, and the board always reads '0 tokens on paid models'. On a local model it reads 0 by design as well (src/apollo/budget.py:103). The fleet test stubs run_tokens (tests/test_apollos_fleet_hands_off_reviews_and_reports_up.py:352).
- Fix the trace proposed: In TaskScheduler._run_agent_loop set events._run_id to the run's id before stream_agent_loop (add a setter in src/events.py); keep a used_tokens count on ApolloTask for every model and show it in apolloPaneModel.budgetLine.
- Now: Fixed. Charged as the run spends, on the task and on the goal above it. The cap is read when each run starts, not in the middle of one.

**2.14 9c. Local models run uncapped** (wired)

- Control: none
- Route: src/apollo/runs.py:185
- Engine: src/apollo/budget.py:42-53, :86-87, :103
- Back to the board: static/js/apolloPaneModel.js:70-73 ('Local models run uncapped.')

**2.15 9d. The admin concurrent-helpers limit (agents_max_concurrent) with a parent and child that must both run** (half-wired)

- Control: static/js/agentsSettings.js:117
- Route: src/agents/runtime.py:257-262
- Engine: src/agents/runtime.py:289-292 (TaskDeferred, 120 s) -> src/task_scheduler.py:4417-4438 (run row deleted, next_run moved; third deferral 40 minutes at :4421-4422) -> :3357-3377 (retried by the tick as background work, which waits for Pantheon to be idle)
- Back to the board: none on Apollo's surfaces (the reason is kept on ScheduledTask.defer_reason, src/task_scheduler.py:4436; the Apollo task still reads 'Working ... is on it.')
- Gap: Default 2 fits one lead plus one delegate. A second delegate from the same running lead, or a goal started while two agent runs are going, is deferred with no word on the board, and comes back as a background run that waits for the person to go idle; a third deferral waits 40 minutes. At 1, a delegate cannot start while its delegating lead's run is still going. A skipped run (agents paused, runs-per-day) also leaves the task Working, since report_failed fires only on error (src/task_scheduler.py:4845).
- Fix the trace proposed: In runtime.plan_for_task do not count the run's own ancestors' runs for an Apollo task; on TaskDeferred or a skip for an Apollo hire set the task's next_step to the reason (task_scheduler.py:4417) and retry as the person's run.
- Now: Partly. A run put off for room says so on the goal and starts when a slot frees. The default limit is still 2.

**2.16 10. Starting the fleet's next runs after a report lands (start callbacks, _start_apollo_after and its wait)** (half-wired)

- Control: none
- Route: src/task_scheduler.py:6350-6354 (start lambda); routes/apollo_routes.py:298-307 (after a person's review answer)
- Engine: src/apollo/runs.py:370-376 -> src/task_scheduler.py:6368-6383 (waits up to 120 s for the finishing run's slot, then run_task_now force, as the person)
- Back to the board: static/js/apolloDeck.js:516 (the next task's state dot)
- Gap: A start that answers False or raises is only logged (src/task_scheduler.py:6381-6383), so the next task stays 'Working ... Its team reported back.' with no run; runs.did_not_start is called only from the person's routes. The wait lives in memory, so a restart during it loses the start, and nothing reconciles Working tasks at startup. It waits only for the finishing run, not for a run of the task it is about to start.
- Fix the trace proposed: In _start_apollo_after call runs.did_not_start for the Apollo task when run_task_now answers False or raises; at scheduler start, move Apollo tasks that are working with no queued or running run to Needs you.
- Now: Fixed. A start that fails says so on the goal, working goals are settled at start-up, and a lead whose run is still going is not started twice.

**2.17 11a. Summon a roster agent by @ name into a chat** (half-wired)

- Control: static/js/agentMention.js:168-187 (pick -> summon.summon), static/js/chat.js:3465-3467 (sends agent=<id>)
- Route: routes/chat_routes.py:1899
- Engine: routes/chat_routes.py:2716-2730 -> src/agents/summon.py:90-123 (its kit and effects table), routes/chat_routes.py:3758, :3807
- Back to the board: the reply in the chat stream
- Gap: Works in an ordinary chat. In Apollo's view the summon chip is hidden (static/cockpit.css:3194-3196) while the summon stays in browser storage for every later send (static/js/summon.js:53), and a summoned turn drops Apollo's frame and its pinned apollo tool (routes/chat_routes.py:2760, :3812). So after one @ pick, or a summon left over from another chat, Apollo's chat silently stops being Apollo and can no longer make a task.
- Fix the trace proposed: In static/js/apolloView.js dismiss the summon on entering Apollo and send agent only for the one message it was picked on.
- Now: Open.

**2.18 11b. Summon a roster agent by @ name into a goal** (missing)

- Control: none (New goal form has no lead picker: static/js/apolloDeck.js:157-200; the task chat box has no @: static/js/apolloTaskChat.js)
- Route: none (lead_agent on POST/PATCH replaces the lead: routes/apollo_routes.py:39, :48)
- Engine: src/apollo/fleet.py:175 (hand_off, reachable only from the lead's own tool call)
- Back to the board: none
- Gap: No control or route adds a named roster agent to a goal's team; only the lead's model can, with fleet delegate agent=<id>.
- Fix the trace proposed: Add POST /api/apollo/tasks/{id}/delegate {agent, brief} in routes/apollo_routes.py calling fleet.hand_off(from_agent='person') then runs.prepare and start_run, and an @ picker on the board.
- Now: Open.

**2.19 12a. Spawn a temporary agent for a single job that is never saved** (wired)

- Control: static/js/apolloDeck.js:178-198 (New goal -> a lead written for it); in chat, Apollo's apollo create_task (src/apollo/tool.py:80-85); for a delegate, fleet delegate with no agent
- Route: routes/apollo_routes.py:242; src/apollo/fleet_tool.py:78
- Engine: src/apollo/tasks.py:102-110 -> src/apollo/goal_lead.py:201-226 (file under <data>/apollo_goal_leads, never in the roster); src/apollo/fleet.py:207-215; src/agents/catalogue.py:130-132 (resolved, never listed)
- Back to the board: routes/apollo_routes.py:214-226 (lead_name) -> static/js/apolloDeck.js:491
- Note: Wired. Caveat: the person cannot shape it (the form sends no name, role, steps or tools), and it starts with the reading kit only.

**2.20 12b. Persist a spawned agent only when the person or an admin chooses to** (missing)

- Control: none
- Route: none
- Engine: none
- Back to the board: none
- Gap: Nothing copies a goal lead into the roster (src/agents/catalogue.py:47 own_root) and no control offers it; goal_lead is referenced only by tasks.py, runs.py and catalogue.py. propose_agent drafts a different, new agent.
- Fix the trace proposed: Add POST /api/apollo/tasks/{id}/keep-lead that writes goal_lead.get(...) through workshop's save into the person's own agents with a new id, and a 'Keep this agent' button in the pane's task view.
- Now: Open.

**2.21 13. Agents sit in departments and teams; does Apollo or a lead use teams when staffing** (half-wired)

- Control: none in Apollo (the hall draws teams: static/js/agents/agentsWindow.js:416, :485)
- Route: routes/agent_routes.py:217, :390 (hall and Hire all only)
- Engine: none: nothing under src/apollo imports src/agents/teams.py; roster uses src/apollo/lead.py:25 with src/agents/suggest.py:82-91 (name, tagline, section words)
- Back to the board: none
- Gap: Teams and their flow exist (src/agents/teams.py:48-60, where flow is 'documentation today') and the roster match reads only an agent's section label. No lead or Apollo reads a team or its flow, so a team's org chart never shapes who is handed what.
- Fix the trace proposed: In fleet_tool.roster also return teams whose members match the need, with each team's flow lines, and name the matching team in goal_lead._fit_line.
- Now: Open.

**2.22 14a. Roster gap: propose_agent -> research and draft -> lint -> proof run for a fit badge** (half-wired)

- Control: none for the person (the lead's fleet propose_agent); retry at static/js/apolloPane.js:432-437
- Route: src/apollo/fleet_tool.py:93-102, :128-131; routes/apollo_routes.py:581-595
- Engine: src/apollo/gaps.py:101-128 (propose) -> :383-443 (build) -> src/agents/workshop.py:242-275 (one JSON draft call) -> src/apollo/gaps.py:224-236 (lint, native tools only) -> :253-278 (evals) -> :304-334 (proof run in a subprocess) -> :337 (badge)
- Back to the board: static/js/apolloPane.js:423-443 ('Agents being made'); Handoffs 'found no agent for' (static/js/apolloPaneModel.js:362)
- Gap: Starts only if a lead's model calls propose_agent; Apollo says nothing in its chat (no post_line in gaps.propose). No research step exists: the draft is one model call. It is proven on the scheduled-work model chain (src/apollo/gaps.py:373), not the model goals run on (src/apollo/runs.py:76), and fails 'No model is set up for scheduled work' when that chain is empty. The build is an in-memory task: a restart leaves the row drafting or proving for good, and retry takes only failed rows (:457).
- Fix the trace proposed: Pass runs.apollos_model's endpoint and model from fleet_tool.fleet into G.start_build; post a line to Apollo's chat in gaps.propose and when it reaches waiting; mark stale drafting/proving rows failed at startup.
- Now: Open.

**2.23 14b. An admin approves -> published platform-wide, versioned, one-click rollback** (wired)

- Control: static/js/apolloPane.js:480 (Approve), :484 (Edit), :486 (Reject), :513 (New version), :523 (Roll back)
- Route: routes/apollo_routes.py:597-648 (admin only)
- Engine: src/apollo/gaps.py:491-527 (approve: versions/<id>/<version> then live), :530-558 (edit, reject), :131-155 (update), :590-601 (rollback); src/agents/catalogue.py:112-116 (platform layer in every account's catalogue)
- Back to the board: static/js/apolloPane.js:532-544 (review section), :493-528 (versions)
- Note: Wired. Caveat: an admin is not told a draft is waiting; it shows only when they open their own Apollo pane.

**2.24 15. The person can talk to any agent on the goal directly (a task chat per delegate)** (wired)

- Control: static/js/apolloPane.js:726 (Team member -> its task view), :785-799 (chat, pop out)
- Route: routes/apollo_routes.py:340 (GET /tasks/{id}/chat), :347 (said)
- Engine: src/apollo/chat.py:68-85; send: static/js/apolloTaskChat.js:264-281 -> /api/chat/steer or /api/chat_stream with agent -> src/agents/summon.py:90
- Back to the board: static/js/apolloTaskChat.js:171-201 (history and live reply); one line in Apollo's chat (src/apollo/chat.py:88)
- Note: Wired through the pane. Caveats: the board's Plan rows are not clickable (static/js/apolloDeck.js:518-526), so the board offers only the goal lead's chat (:548-552); a delegate has no chat until its first run starts (src/apollo/chat.py:75-76).

**2.25 16. The plan on the board (Part 1: 'the plan as checkable steps')** (half-wired)

- Control: static/js/apolloDeck.js:516-529
- Route: routes/apollo_routes.py:332 (team)
- Engine: src/apollo/fleet.py:241-258 (members = the goal and its delegates)
- Back to the board: static/js/apolloDeckModel.js:47-53
- Gap: The board's Plan is the list of fleet tasks, so until a delegate exists it is one row, the goal itself. The lead's own plan (update_plan, in its kit at src/apollo/goal_lead.py:47) is read by nothing in src/apollo or the deck.
- Fix the trace proposed: Have fleet.team return the lead's latest update_plan steps from its run's step log and draw them in apolloDeck._drawGoal above the delegates.
- Now: Fixed. The board's Plan is the lead's own steps, ticked as it ticks them. Each teammate's plan is kept too.

**2.26 17. A saved roster agent as a delegate (hire inputs and its delivery contract)** (half-wired)

- Control: none (fleet delegate agent=<id>)
- Route: src/apollo/fleet_tool.py:78-80
- Engine: src/apollo/runs.py:46-73 (required inputs filled with stand-ins: the goal text, first choice, 0, 09:00), src/agents/runtime.py:492-566 (the agent's own delivers still checked), src/apollo/runs.py:339-345
- Back to the board: static/js/apolloDeck.js:423 (child shows 'The run didn't deliver everything it should have. Run it again?')
- Gap: A saved agent is run on Apollo's brief but is still held to its manifest's contract and inputs, so one that promises a titled document or a file comes back short, goes to Needs you and its hire is flagged (src/task_scheduler.py:6357-6364), after its kit was cut to the lead's.
- Fix the trace proposed: In runtime.plan_for_task set delivers to [{'kind': 'answer'}] for a hire that belongs to an Apollo task.
- Now: Fixed. A saved agent on a goal owes its report, not its usual delivery.

Notes from the trace of this area: Method: code read in a frozen checkout of dev; no tests or servers run. Two claims were checked by executing read-only snippets with the project's interpreter against a scratch data dir: (a) ToolRunSecurityContext.decision_for at the default rung holds every fleet call after a fleet roster result, a first delegate, a child's report, or any read_file/ls/web_search; (b) goal_lead.fields gives a default lead web_search, web_fetch, read_file, ls, update_plan with network_egress 'ask', and bash/computer/write_file as 'ask' when named. Cross-cutting: 1. The same classification branch covers the `apollo` tool (src/tool_capabilities.py:1676-1689), so in Apollo's own chat an `apollo status` followed by `create_task` in one turn is probably held for approval too. Not verified in a chat turn. 2. src/apollo/runs.py:223 wipes the person's answer for every Needs-you answer, not only fleet ones. 3. Against the known symptom: '0 tokens' is explained by 9b (never counted, and local is 0 by design); 'the plan is just the goal' by row 16; 'nothing handed off' by rows 1b/2 (gate) and 'nothing done on the workstation' by 8b (reading kit and ceiling). 4. frame.TOOLS pins `fleet` for Apollo's chat (src/apollo/frame.py:53) while the chat route always withholds it (routes/chat_routes.py:2488); harmless but contradictory. 5. Fleet tests stub run_tokens and call fleet functions directly; none drives the tool through the approval gate.

## 3. Real hands: the workstation and the phone

| # | Feature | At cbdd32a | Now | Blocks a goal | Checked |
|---|---|---|---|---|---|
| 3.1 | Each person has their own Linux workstation and Android phone, isolated, each its own service | Half-wired | Open: your call |  | read |
| 3.2 | Workspace, workstation and phone assigned at account creation, existing accounts backfilled | Half-wired | Open: your call |  | read |
| 3.3 | Apollo's leads and delegates resolve the workspace from the account by default | Wired | Wired |  | run |
| 3.4 | Agent mode in a normal chat resolves the workspace by default (regression: "No active workspace is set" with the Workstation panel open) | Half-wired | Partly |  | run |
| 3.5 | Workstation and phone tools exist and run (terminal, files, browser, desktop mouse and keyboard, phone screen and touch) | Wired | Wired |  | read |
| 3.6 | A goal lead or its delegates can hold the workstation and phone tools | Half-wired | Fixed | yes | run |
| 3.7 | Where a hire's shell command runs: workstation on, or on but down | Wired | Wired |  | run |
| 3.8 | Where a hire's shell command runs: workstation off or not configured | Half-wired | Open |  | read |
| 3.9 | Capability routing: desktop and phone work goes to a model with vision, reasoning and tools above about 12B; smaller models fall back to shell and web fetch | Half-wired | Open |  | read |
| 3.10 | Watch live: pane Computer card -> live workstation screen | Wired | Wired |  | read |
| 3.11 | Live thumbnail of the workstation (and phone) in the pane | Missing | Open |  | read |
| 3.12 | Watch live: the phone window | Wired | Wired |  | read |
| 3.13 | Browser card in the pane ("the same for the phone and browser when they're up") | Missing | Open |  | read |
| 3.14 | Take control and hand back; the agent never fights for the cursor | Wired | Wired |  | read |
| 3.15 | Activity view screen: live while running, last frames once done | Missing | Open |  | read |
| 3.16 | Ops pass to whichever device fits: build and deploy on the workstation, app flows on the phone, both in one goal | Half-wired | Partly |  | read |
| 3.17 | apt, sudo and Docker inside the workstation | Half-wired | Partly |  | run |
| 3.18 | Approval for execute_code in a lead run nobody is watching | Half-wired | Fixed | yes | run |

**3.1 Each person has their own Linux workstation and Android phone, isolated, each its own service** (half-wired)

- Control: static/js/apolloPane.js:321 (Devices rows); static/js/workstation.js:268 (distro pick)
- Route: routes/workstation_routes.py:281 (GET /status), :882 (GET /phone); owner scoping :539 (_mine), :860 (_phone_mine)
- Engine: src/workstation_access.py:278 (workstation_for), :162 (one account per person); src/phone_runtime.py:27 (phone_for); docker-compose.yml:327 (workstation), :487 (workstation-vm), :545 (android-vm); workstation/protocol.py:713 (placement own)
- Back to the board: static/js/apolloPane.js:341-347
- Gap: A VM per person exists only on a KVM host: src/workstation_client.py:211-230 falls back to one shared container with a Unix account each, and sudo defaults on (src/workstation_access.py:354-366), so root there reads every home. The phone needs KVM plus an admin running `docker compose run --rm android-vm accept-license` (docker-compose.yml:531-533), and non-admins have can_use_workstation False (core/auth.py:38), so they get neither until granted.
- Fix the trace proposed: core/auth.py DEFAULT_PRIVILEGES: can_use_workstation True (or grant it in the account-creation route); when effective_backend() is container, make sudo_wanted() default False.
- Now: Open: your call. A VM each needs KVM; see the calls at the top.

**3.2 Workspace, workstation and phone assigned at account creation, existing accounts backfilled** (half-wired)

- Control: none (trigger: account creation routes/auth_routes.py:362 and :700; startup app.py:1879)
- Route: routes/auth_routes.py:224 (_make_their_workspace)
- Engine: src/workstation_access.py:820 (provision_home) -> :799 (ensure_ready) -> src/workstation_client.py:738 (ensure); backfill src/workstation_access.py:838 (provision_all)
- Back to the board: static/js/apolloPane.js:297 (Computer card state from GET /api/workstation/status, fetched :611)
- Gap: provision_home returns None unless routes_tools(owner) (src/workstation_access.py:826), which needs can_use_workstation, False for every non-admin by default (core/auth.py:38): only admins get a home made. Only the workstation home is made; no phone is started or assigned, and nothing is recorded on the account.
- Fix the trace proposed: Grant can_use_workstation at account creation (routes/auth_routes.py:362/:700) before calling provision_home; in provision_home also call phone_runtime.phone_for(owner) and save the default device choice.
- Now: Open: your call. Non-admins hold no workstation by default; see the calls at the top.

**3.3 Apollo's leads and delegates resolve the workspace from the account by default** (wired)

- Control: none (a lead's run)
- Route: none
- Engine: src/agents/runtime.py:111 (workspace_for: the person's projects folder) -> :363; src/task_scheduler.py:6077-6082 (workspace_in_workstation); src/tool_execution.py:1423 (station_workspace); src/agent_tools/workstation_tools.py:1310 (station_folder)
- Back to the board: src/agent_tools/workstation_tools.py:1434 (get_workspace answer); result keys ran_in/ran_as :1202

**3.4 Agent mode in a normal chat resolves the workspace by default (regression: "No active workspace is set" with the Workstation panel open)** (half-wired)

- Control: static/js/chat.js:3462 (workspace form field)
- Route: routes/chat_routes.py:1872 (POST /api/chat_stream), :1944 (_resolve_posted_workspace)
- Engine: src/agent_loop.py:8170-8187 (canned reply, returns before any model call); guard src/agent_loop.py:3230-3254
- Back to the board: src/agent_loop.py:8175 (the canned text streamed as the reply)
- Gap: Fixed only when workstation_tools.routes("bash", owner) is true (src/agent_loop.py:3246). For a non-admin without can_use_workstation (the default), or with workstation_route_tools off, any message matching "in the workspace" still gets the canned reply with no model call. _AGENT_RULES (src/agent_loop.py:919 and :937) still tells every model to send people to /workspace pick and never mentions the workstation home.
- Fix the trace proposed: src/agent_loop.py _explicitly_references_missing_workspace: return False whenever workstation_client.enabled(), and otherwise default the workspace to tool_execution.projects_root(owner) in routes/chat_routes.py _resolve_posted_workspace; reword the two _AGENT_RULES lines.
- Now: Partly. Holds for anyone whose tools route to their workstation (every admin by default), and is pinned on dev by `tests/test_agent_mode_reaches_the_workstation_with_no_folder_picked.py`, which passes on this branch. Still the canned line for an account that holds no workstation (row 3.2, the owner's call).

**3.5 Workstation and phone tools exist and run (terminal, files, browser, desktop mouse and keyboard, phone screen and touch)** (wired)

- Control: Agent-mode chat tool call (tool cards: static/js/agentThread.js:273, :523)
- Route: none (tool calls). Registered: bash src/tool_schemas.py:44, python :58, read_file :108, grep :124, glob :142, ls :157, get_workspace :171, write_file :179, edit_file :195, apply_patch :212, agent_browser :585, network :661, shell_with_login :687, git :720, computer :768 (desktop, and the phone with screen: phone)
- Engine: src/tool_execution.py:1623 and :1662 -> src/agent_tools/workstation_tools.py:1209 (nine shell and file tools, set at :85); src/agent_tools/computer_tools.py:472 (computer; phone branch :488-491, :536-547); src/local_browser.py:749 (agent_browser)
- Back to the board: src/agent_tools/workstation_tools.py:1202 (ran_in, ran_as); src/agent_tools/computer_tools.py:592-597 (screenshot image); static/js/agentTurn.js:216

**3.6 A goal lead or its delegates can hold the workstation and phone tools** (half-wired)

- Control: static/js/apolloDeck.js:184 (go: POST /api/apollo/tasks with title, brief, space_id, start; no lead spec)
- Route: routes/apollo_routes.py:242-251 (tasks.create with no lead=); chat path src/apollo/tool.py:81-85
- Engine: src/apollo/tasks.py:103-106 -> src/apollo/goal_lead.py:201 (write) -> :175 (_kit) -> :47 (DEFAULT_TOOLS); run kit src/agents/runtime.py:323, :354-356; delegate cut src/apollo/fleet.py:131-132, ceiling :139-152 and :202
- Back to the board: none (no workstation step is ever made)
- Gap: A goal started from the board always gets DEFAULT_TOOLS = web_search, web_fetch, read_file, ls, update_plan (goal_lead.py:47) plus fleet: no bash, python, write_file, computer or agent_browser. They enter a kit only if Apollo's talk model names them in create_task lead.tools, and nothing tells it the names or that a workstation exists (src/apollo/frame.py:19-43; src/tool_schemas.py:376). Every delegate, including the saved agent _fit_line (goal_lead.py:130) says to hand to, is cut to that kit, so it loses its own bash and computer.
- Fix the trace proposed: src/apollo/goal_lead.py: give _kit the owner and, when workstation_access.routes_tools(owner) is true, default to DEFAULT_TOOLS + bash, python, write_file, edit_file, glob, grep, agent_browser, computer (raise TOOLS_MAX to 13); add one line to src/apollo/runs.py apollo_brief naming the workstation and phone tools the lead holds.
- Now: Fixed. The default kit holds the shell, the file tools and `computer`, which works the desktop and the phone. Run on the workstation; not run on a phone (no KVM here).

**3.7 Where a hire's shell command runs: workstation on, or on but down** (wired)

- Control: none (a hire's bash or python tool call)
- Route: none
- Engine: src/tool_execution.py:1623 (_runs_in_workstation) -> :1662-1668 (run_in_workstation, above every host path) -> src/agent_tools/workstation_tools.py:1230 (workstation_for), :1235 (sync_config: sudo, network) -> src/workstation_client.py:777 (exec, as the person's account); down or refused: workstation_tools.py:1237-1238 and :1257-1258 return the error sentence, never the host
- Back to the board: src/agent_tools/workstation_tools.py:1202-1206 (ran_in: workstation, ran_as) -> static/js/agentThread.js:523

**3.8 Where a hire's shell command runs: workstation off or not configured** (half-wired)

- Control: none (a hire's bash or python tool call)
- Route: none
- Engine: src/agent_tools/workstation_tools.py:135 (routes() false) -> src/tool_execution.py:1706-1712 (_call_mcp_tool -> _direct_fallback on the Pantheon host, $PANTHEON_PROJECTS from :474); non-admin refused :1639-1657
- Back to the board: tool result with no ran_in key; approval card words src/tool_capabilities.py:1740 ("Runs code on this machine")
- Gap: With the workstation off or unaddressed (any stack without PANTHEON_WORKSTATION_URL, src/workstation_client.py:349-370), an admin's hire shell runs on the Pantheon server host and the result does not say so; only the missing ran_in key and the approval card's words differ. A non-admin is refused with a sentence.
- Fix the trace proposed: src/tool_execution.py host branch (:1706): add ran_in: "pantheon" plus a one-line note to bash/python results of a hired run (tool_policy.hired), or refuse them when no workstation is configured.
- Now: Open.

**3.9 Capability routing: desktop and phone work goes to a model with vision, reasoning and tools above about 12B; smaller models fall back to shell and web fetch** (half-wired)

- Control: none
- Route: none
- Engine: facts exist: src/agents/needs.py:66 (route_facts: vision, reasoning, tools), src/agents/fit.py:86 (fit badge); only use at run time is a logged warning, src/task_scheduler.py:6101-6104 -> src/agents/needs.py:146; model chosen at src/apollo/runs.py:100-108 (_run_on) and :168-222
- Back to the board: none (a progress line in the run log only)
- Gap: Nothing routes by capability. Every written lead and delegate runs on Apollo's chat model (runs.py:106-108), a written lead declares no needs (src/apollo/goal_lead.py:176-180), computer is offered whatever the model (src/agent_loop.py:8048 asks only whether the workstation is reachable), and there is no size check or shell and web-fetch fallback. src/apollo/lead.py:38-39 reads the fit badge for fit.model_for(owner), the scheduled-task model (fit.py:100), not the model the run gets.
- Fix the trace proposed: src/apollo/runs.py prepare(): when the lead's kit holds computer or agent_browser, call needs.route_facts(chat_url, chat_model); if vision is False, put first.endpoint_url/model on a candidate from task_endpoint.resolve_task_candidates whose vision is True, else drop computer from the kit; pass the run's model into lead.candidates from fleet_tool.roster and goal_lead._best_fit.
- Now: Open.

**3.10 Watch live: pane Computer card -> live workstation screen** (wired)

- Control: static/js/apolloPane.js:297-306 (Computer card), :341 (Devices row)
- Route: routes/workstation_routes.py:281 (GET /status), :664 (GET /desktop), :723 (WS /desktop/websockify), :606 (GET /screen)
- Engine: src/workstation_access.py:1018 (status_for); src/workstation_client.py:876 (screenshot); routes/workstation_routes.py:584 (_watched)
- Back to the board: static/js/workstationScreen.js:1485 (openWorkstationScreen), frame poll :514

**3.11 Live thumbnail of the workstation (and phone) in the pane** (missing)

- Control: static/js/apolloPane.js:308-314 (card draws a dot, "Workstation", the state word and a sentence)
- Route: none (the pane never calls /api/workstation/screen)
- Engine: none
- Back to the board: none
- Gap: The Computer card has no image: static/js/apolloPaneModel.js:110-115 returns only label, state, sentence and opens, and the pane fetches only /api/workstation/status and /api/workstation/phone (apolloPane.js:611, :613).
- Fix the trace proposed: static/js/apolloPane.js _computerSection: when c.state is up, fetch GET /api/workstation/screen (JSON frame, routes/workstation_routes.py:606) and draw it as an img, refreshed on the pane's poll with If-None-Match; the same for the phone row.
- Now: Open.

**3.12 Watch live: the phone window** (wired)

- Control: static/js/apolloPane.js:344-347 (Devices phone row)
- Route: routes/workstation_routes.py:882 (GET /phone), :899 (POST /phone), :922 (GET /phone/screen), :1026 (WS /phone/websockify)
- Engine: src/phone_runtime.py:27 (phone_for) -> :86 (PhoneClient.phone), :139 (phone_screen)
- Back to the board: static/js/phoneWindow.js:1256 (openPhone), :521-530 (state and screen)

**3.13 Browser card in the pane ("the same for the phone and browser when they're up")** (missing)

- Control: none (static/js/apolloPane.js:321-351 draws Workstation and phone rows only)
- Route: routes/workstation_routes.py:752 (GET /browser) exists, never called by the pane
- Engine: src/local_browser.py:749 (browser_for)
- Back to the board: none in the pane (the dock has a browser surface, static/js/cockpitWorkspace.js:46)
- Gap: The pane has no browser row or card; the browser's live view is reachable only from the right-hand dock outside the Apollo pane.
- Fix the trace proposed: static/js/apolloPane.js _devicesSection: add a Browser row from GET /api/workstation/browser that opens the agent-browser window (MODAL_IDS.browser, cockpitWorkspace.js:48).
- Now: Open.

**3.14 Take control and hand back; the agent never fights for the cursor** (wired)

- Control: static/js/workstationScreen.js:1281 (take), :1274 (hand back); static/js/phoneWindow.js:1005, :1011
- Route: routes/workstation_routes.py:647 (POST /control), :636 (GET /control), :868 (POST /phone/control), :621 (POST /input, holder person)
- Engine: src/workstation_client.py:774 (control) -> workstation/agentd.py:953; agent input refused while a person holds: workstation/agentd.py:1549-1552 (desktop), :1086-1090 (phone) -> src/agent_tools/computer_tools.py:561-564 (BUSY_ADVICE to the model)
- Back to the board: static/js/workstationScreen.js:496 (holder poll), :1061-1073; static/js/phoneWindow.js:476-478

**3.15 Activity view screen: live while running, last frames once done** (missing)

- Control: static/js/apolloPane.js:739-803 (_drawTask: facts, question, team, budget, run button, task chat)
- Route: none (routes/apollo_routes.py has no screen or frames route for a task)
- Engine: none (screenshots exist only as tool-result images in the lead's chat, src/agent_tools/computer_tools.py:592-597)
- Back to the board: none (static/js/apolloPaneModel.js:130-140 chatEntries keeps text only)
- Gap: The activity view shows no screen at all, live or recorded; no frames are stored per run and the task view never links to the workstation or phone window.
- Fix the trace proposed: static/js/apolloPane.js _drawTask: while task.state is working, draw GET /api/workstation/screen with a button calling openWorkstationScreen; when done, show the last images from the task session's tool events (GET /api/history/{session_id}).
- Now: Open.

**3.16 Ops pass to whichever device fits: build and deploy on the workstation, app flows on the phone, both in one goal** (half-wired)

- Control: none
- Route: none
- Engine: one tool covers both screens: src/agent_tools/computer_tools.py:87 (SCREENS desktop, phone), :488-491, :536-547; src/tool_index.py:102; shell work src/agent_tools/workstation_tools.py:1209
- Back to the board: src/agent_tools/computer_tools.py:577-597 (caption Screen or Phone, with the image)
- Gap: The mechanism exists for a run that holds bash and computer, but nothing routes by device: the lead's brief, runbook and fleet lines never mention the workstation or the phone (src/apollo/runs.py:228-252, src/apollo/goal_lead.py:52-59, src/apollo/fleet.py:445-452), and a default lead holds neither tool (see the kit row).
- Fix the trace proposed: After the kit fix, add to src/apollo/runs.py apollo_brief one line per device held: bash for build and deploy on the workstation, computer with screen: phone for app flows.
- Now: Partly. The lead is told its shell is the person's real workstation. Nothing tells it about the phone.

**3.17 apt, sudo and Docker inside the workstation** (half-wired)

- Control: none (a bash tool call)
- Route: none
- Engine: sudo on by default: src/workstation_access.py:354-366 (sudo_wanted) pushed by :622 (sync_config) -> workstation/ubuntu.py:457-481 (sudoers rule); command via src/workstation_client.py:777 (exec)
- Back to the board: bash result stdout, stderr, exit_code with ran_in (src/agent_tools/workstation_tools.py:1202)
- Gap: sudo apt-get works wherever a run holds bash. Docker is not in the image (workstation/provision.sh installs none) and its daemon can start only in a person's own VM; in the container backend, the default without KVM, the service is unprivileged with no added capability (docker-compose.yml:324-327). A default goal lead holds no bash, so no goal reaches either.
- Fix the trace proposed: workstation/provision.sh: add docker.io to the VM image's package list; in the container backend have the bash result say Docker needs the VM backend.
- Now: Partly. apt and `apt-get install docker.io` ran for real in the container workstation. The Docker daemon cannot start there (not privileged, no service manager); it needs the VM backend.

**3.18 Approval for execute_code in a lead run nobody is watching** (half-wired)

- Control: static/js/apolloPane.js:215-233 (Allow once / Deny row), :283; static/js/apolloDeck.js:422
- Route: routes/apollo_routes.py:366-372 (GET /api/apollo/approvals); answer POST /api/tasks/{id}/runs/{run_id}/answer (apolloPane.js:223)
- Engine: src/apollo/goal_lead.py:118 (every non-read effect ask) -> src/agents/runtime.py:321 -> src/task_scheduler.py:6074, :6648 -> src/agent_loop.py:7905 -> src/tool_capabilities.py:2992-3001 (asks) -> src/task_scheduler.py:6804-6821 (TaskWaiting; may_wait from :4346) -> :4399-4403 (run waiting) -> :5935 (_park_plain_run, notification :5978)
- Back to the board: src/apollo/chat.py:126 (waiting_approvals) -> Needs you in the pane and on the board
- Gap: The run does park and the card shows under Needs you, but the goal's own state stays working (nothing calls tasks.set_state on park), so the board card reads Working while it waits. A written lead asks for every bash, python, computer, write_file and web_fetch call (network_egress is ask: src/tool_capabilities.py:131-134), one card per call, and the Computer Use lift comes after the hire table (src/tool_capabilities.py:2671-2691) so it never applies. "Everything else just happens" does not hold for workstation work.
- Fix the trace proposed: src/apollo/goal_lead.py _effects: when workstation_access.routes_tools(owner), set execute_code, write_workspace, network_egress and read_public to allow (keep destructive and external_side_effect ask); in src/task_scheduler.py _park_plain_run set the Apollo task to needs_you with the card's tool as the question.
- Now: Fixed. Inside the person's own workstation the kit's work is allowed; Computer Use then decides whether anything asks. A parked run reads as waiting for an OK.

Notes from the trace of this area: Root cause of "nothing is done on the workstation": pressing go on the board (static/js/apolloDeck.js:184 -> routes/apollo_routes.py:248) never passes a lead spec, so the lead always gets web_search, web_fetch, read_file, ls, update_plan plus fleet (src/apollo/goal_lead.py:47), and every delegate is cut to that kit (src/apollo/fleet.py:131). The only workstation touches a default lead can make are read_file and ls. The path that does reach the workstation today is create_task with lead_agent naming a saved agent that has bash or computer; it runs under that agent's own effects table. Other cross-cutting points: - goal_lead.write (src/apollo/goal_lead.py:210-216) silently falls back to the plain lead when Apollo's spec fails workshop.check, so a kit Apollo asked for can vanish with no word. - Once a lead does hold bash, every call parks on a card, and web_fetch asks even for the default lead (network_egress is not in ALLOWED_EFFECTS, goal_lead.py:48). The kit fix and the effects fix have to land together, or the run stalls at its first step. - A written lead's budget is max_steps 30 and max_minutes 20 (goal_lead.py:179), which is tight for apt or Docker installs. - The take-over gate covers computer input on the desktop and phone only; I did not check whether bash or agent_browser pause while the person holds the screen. - fleet roster's fit badge is read for the scheduled-task model, not the model the goal runs on (src/apollo/lead.py:38-39 against src/apollo/runs.py:100-108). Not verified by running: no interpreter here has fastapi, so selectable_tool_names() could not be evaluated. That computer, agent_browser, git, apply_patch, shell_with_login and network are selectable is read statically from TOOL_TAGS (src/agent_tools/__init__.py:113-170) and the schemas in src/tool_schemas.py. The live-screen and phone windows were traced in code only, never opened. Nothing under either tree was written.

## 4. The surface: the Chat/Apollo switch, the chat and the deck

| # | Feature | At cbdd32a | Now | Blocks a goal | Checked |
|---|---|---|---|---|---|
| 4.1 | Chat / Apollo switch (in, out, one click back to Chat) | Wired | Wired |  | read |
| 4.2 | Entering and leaving Apollo page (hidden/restored, Agent mode forced) | Wired | Wired |  | read |
| 4.3 | Apollo bar: name, space switcher, New chat, Earlier, pane button | Wired | Wired |  | read |
| 4.4 | Apollo bar: settings gear (model fields) | Half-wired | Open |  | read |
| 4.5 | Main chat as the Apollo timeline (you, it, First light, check-ins, cards) | Half-wired | Partly | yes | run |
| 4.6 | Goal or task as a compact row under the message that started it | Missing | Partly |  | run |
| 4.7 | Results as one line plus a link to the detail | Half-wired | Fixed |  | run |
| 4.8 | Stating a goal in Apollo's chat makes a goal card | Half-wired | Partly | yes | read |
| 4.9 | Deck: goals rail (cards with state, lead, spend) | Wired | Wired |  | read |
| 4.10 | Deck: New goal form (Start it) | Half-wired | Fixed | yes | run |
| 4.11 | Deck: Home (running now, since you last looked, spent) | Wired | Wired |  | read |
| 4.12 | Deck board: the plan | Half-wired | Fixed | yes | run |
| 4.13 | Deck board: on it now, spend line and the lead chat as a live signal | Half-wired | Fixed | yes | run |
| 4.14 | Deck board: handoffs | Wired | Wired |  | read |
| 4.15 | Deck: Needs you column (questions and approvals answered in place) | Wired | Wired |  | read |
| 4.16 | Moving between main chat, a goal, a task report and a task chat with back paths | Half-wired | Open |  | read |
| 4.17 | Composer under the deck is not clipped | Wired | Wired |  | run |
| 4.18 | How much of the chat thread stays visible with the deck mounted | Half-wired | Fixed |  | run |
| 4.19 | New conversation | Half-wired | Open |  | read |
| 4.20 | Earlier conversations | Half-wired | Open |  | read |
| 4.21 | The model Apollo's chat starts with on a fresh account | Half-wired | Open | yes | read |
| 4.22 | Long work never blocks the composer | Wired | Wired |  | read |
| 4.23 | Phone width: the deck and the pane as a full-screen sheet | Half-wired | Fixed |  | run |
| 4.24 | Quality bar: placeControl observer, polling loops, redraws that wipe input | Half-wired | Partly |  | run |
| 4.25 | Control pane in the sidebar's place: Chats and Email sections | Wired | Wired |  | read |
| 4.26 | closeFloatingTaskChats | Dead | Open |  | read |

**4.1 Chat / Apollo switch (in, out, one click back to Chat)** (wired)

- Control: static/js/modeSwitch.js:36 (click), mounted static/js/assistant.js:541
- Route: routes/assistant_routes.py:133 (GET /api/assistant/session, toApollo); toChat is client-only static/js/assistant.js:528
- Engine: none (navigation): static/js/sessions.js:2146 selectSession -> :2505 pantheon:session-changed
- Back to the board: static/js/assistant.js:465 enterApolloView / :483 leaveApolloView; lit by static/js/modeSwitch.js:45
- Note: Works on desktop. Chat goes to localStorage pan-last-chat if it is in the cached list, else presses New chat (assistant.js:537-538). At phone width the Apollo bar likely overflows onto it (see phone row).

**4.2 Entering and leaving Apollo page (hidden/restored, Agent mode forced)** (wired)

- Control: static/js/assistant.js:499 (session-changed listener) and :506 (session-cleared)
- Route: routes/assistant_routes.py:146 (GET /api/assistant/settings, to recognise Apollo's session) + routes/apollo_routes.py:416 (spaces)
- Engine: none (page state): static/js/apolloView.js:144 enter, :166 leave; Agent mode static/js/sessions.js:2196 and static/js/apolloView.js:128
- Back to the board: static/cockpit.css:3181-3206 (controls hidden under html.apollo-view); static/js/apolloDeck.js:717 unmount; placeholder static/js/apolloView.js:175
- Note: Nits only: sessions.js:2196 sets Agent before apolloView._agentMode can record the prior mode, so leaving to a new chat stays in Agent; _ensureHeaderAffordances (assistant.js:437) has no generation guard, so two fast chat switches can resolve out of order; a reload on Apollo's top chat does not return to Apollo (sessions.js:2179 treats folder Assistant as transient).

**4.3 Apollo bar: name, space switcher, New chat, Earlier, pane button** (wired)

- Control: static/js/apolloView.js:77-114 (_buildBar); buttons static/js/apolloConversations.js:159-169; pane static/js/apolloView.js:64
- Route: routes/apollo_routes.py:484 (POST /spaces/{id}/chat), :492 (conversations/new), :501 (conversations/earlier)
- Engine: src/apollo/spaces.py:405 chat_for; src/apollo/conversations.py:55
- Back to the board: static/js/apolloSpaces.js:113 selectSession; static/js/apolloPane.js:1346 openApolloPane
- Note: All press through. Two wrong labels: the name is hard-coded 'Apollo' because assistant.js:465 never passes hooks.name (a renamed Apollo still reads Apollo); the switcher's top entry says 'All spaces' (apolloView.js:111) while the deck reads ?space=top (apolloSpaces.js:77), which is the top layer only, so goals inside spaces are not listed under that label.

**4.4 Apollo bar: settings gear (model fields)** (half-wired)

- Control: static/js/apolloView.js:103 -> static/js/assistant.js:404 openAssistantSettings; model fields :200-213
- Route: routes/assistant_routes.py:170 (PATCH /api/assistant/settings)
- Engine: routes/assistant_routes.py:193-196 writes CrewMember.model/endpoint_url; read only by check-ins src/task_scheduler.py:6091
- Back to the board: static/js/assistant.js:365 toast 'Apollo settings saved'
- Gap: The modal's Model endpoint and Model write the crew member, but Apollo's chat runs on Session.model and a goal's lead runs on that same session's model (src/apollo/runs.py:76-97). Changing the model here changes neither the chat nor any goal run.
- Fix the trace proposed: In routes/assistant_routes.py update_assistant_settings, write model and endpoint_url through to the Apollo session row (crew.session_id) as well, or remove the two fields and point at the composer's picker.
- Now: Open.

**4.5 Main chat as the Apollo timeline (you, it, First light, check-ins, cards)** (half-wired)

- Control: static/index.html:1763 composer; static/js/chat.js:2623 handleChatSubmit
- Route: routes/chat_routes.py:2755-2773 (Apollo frame on /api/chat_stream)
- Engine: routes/chat_routes.py:3812 pinned_tools -> agent loop; server lines via src/apollo/chat.py:107 post_line -> core/session_manager.py:243
- Back to the board: static/js/sessions.js:2366 history render only on selectSession; none for server-posted lines
- Gap: Lines the server posts into Apollo's chat (run landed src/apollo/runs.py:377, run failed :129, check-in src/task_scheduler.py:5641, task-chat line routes/apollo_routes.py:361) are only stored. Nothing pushes them or re-reads the open thread: the deck poll (static/js/apolloDeck.js:558) never touches #chat-history, so a 'Done:' line appears only after a reload or re-select. No card type is drawn in the thread; First light is off until set in the pane (src/apollo/rhythm.py:63).
- Fix the trace proposed: Return the Apollo chat's message_count in GET /api/apollo/state and, in apolloDeck.refresh, when it grew and no stream is running, fetch /api/history tail and append the new assistant lines to #chat-history.
- Now: Partly. Apollo's lines about a goal (on it, done, needs you) are drawn in the open thread on the deck's next poll, each with its goal's row. An approval card is still not drawn in the thread, and First light stays off until set in the pane.

**4.6 Goal or task as a compact row under the message that started it** (missing)

- Control: none
- Route: none
- Engine: src/apollo/tool.py:80-96 (create_task returns task in the tool result)
- Back to the board: static/js/agentThread.js:122 (generic tool card labelled 'Apollo')
- Gap: No renderer turns an apollo tool result or a task id into a goal row with a state in the thread; the model's create_task shows as a generic tool card. A goal started from the New goal form leaves nothing in the chat at all (routes/apollo_routes.py:242-262 posts no line).
- Fix the trace proposed: In the history/stream renderer, when a tool result for 'apollo' carries task.id, draw a one-line row (dot, title, lead, state) that calls apolloDeck.openGoal(id); have POST /api/apollo/tasks post one 'On it' line with apollo_task_id.
- Now: Partly. Each of Apollo's lines about a goal carries that goal's row: state, lead, how far the plan has got, and one press opens it. The New goal form now leaves such a line. A goal the model makes in chat still shows as the model's own reply and a generic tool card.

**4.7 Results as one line plus a link to the detail** (half-wired)

- Control: none
- Route: none (scheduler hook src/task_scheduler.py:6349)
- Engine: src/apollo/runs.py:377-380 posts the line with metadata apollo_task_id; src/apollo/chat.py:121
- Back to the board: none
- Gap: The line is stored with apollo_task_id but no file under static/ reads that key, so the line is plain text with no link to its goal. report_failed uses a different key, apollo_task (runs.py:129). The line always goes to the top-layer chat (chat.py:98-104), even for a goal in a space.
- Fix the trace proposed: In sessions.js _renderHistoryMessage, when metadata.apollo_task_id (or apollo_task) is set, append an 'Open' button that calls apolloDeck.openGoal(id); use one key in runs.py:129; post to spaces.chat_for(task.space_id).
- Now: Fixed. Both kinds of line carry the goal's row, which opens the goal.

**4.8 Stating a goal in Apollo's chat makes a goal card** (half-wired)

- Control: static/index.html:1763 composer
- Route: routes/chat_routes.py:2755 (/api/chat_stream with Apollo frame)
- Engine: routes/chat_routes.py:3812 pins src/apollo/frame.py:53 TOOLS; src/apollo/tool.py:80 create_task -> :172 start_run
- Back to the board: static/js/apolloDeck.js:558 poll -> :202 rail (within 5 s; the goal is not opened)
- Gap: A goal is made only if the model chooses to call apollo create_task; the only push is prompt text (frame.py:26). No server rule turns a stated goal into a task, so a small local model that answers in prose spawns nothing.
- Fix the trace proposed: In chat_routes after an Apollo turn that made no apollo call, run a cheap server-side intent check (or a forced tool_choice first step) and call tasks.create + runs.prepare; have the deck open a goal whose started_by is apollo and created_at is newer than the last poll.
- Now: Partly. See row 1.1.

**4.9 Deck: goals rail (cards with state, lead, spend)** (wired)

- Control: static/js/apolloDeck.js:140-155 (_card)
- Route: routes/apollo_routes.py:228 (GET /api/apollo/tasks)
- Engine: src/apollo/tasks.py:284 to_dict + routes/apollo_routes.py:214 _led
- Back to the board: static/js/apolloDeck.js:202-221 (_drawRail), model static/js/apolloDeckModel.js:32-43
- Note: Spend is spent_tokens, which counts only API-billed endpoints, so a card on a local model never shows spend. A goal created with no lead is stored as working (src/apollo/tasks.py:115) with no run and no Start control (static/js/apolloPaneModel.js:92).

**4.10 Deck: New goal form (Start it)** (half-wired)

- Control: static/js/apolloDeck.js:157-200
- Route: routes/apollo_routes.py:242-262 (POST /api/apollo/tasks)
- Engine: src/apollo/tasks.py:68-120 -> src/apollo/goal_lead.py:201 write -> src/apollo/runs.py:155 prepare -> src/apollo/tool.py:172 start_run -> src/task_scheduler.py:9267 (spawned)
- Back to the board: static/js/apolloDeck.js:191-192 (toast, openGoal)
- Gap: The form sends title, brief and space only; TaskIn has no lead spec (apollo_routes.py:33-41), so every form goal gets the plain written lead whose kit is the reading kit web_search, web_fetch, read_file, ls, update_plan (goal_lead.py:47, :104): no shell and no workstation tool, so nothing can be done on the workstation from Start it. The toast says 'On it' even when the response has started:false (apolloDeck.js:191). No budget or lead field.
- Fix the trace proposed: In src/apollo/goal_lead.py give a lead with no spec a working kit (shell and workstation tools plus fleet, effects ask), or have POST /api/apollo/tasks ask Apollo's model for the lead spec before tasks.create; in apolloDeck.js:191 branch on t.started === false.
- Now: Fixed. The lead holds a working kit, the form leaves an "On it" line, the button reads "Starting…" at once, and the toast says why when the goal did not start.

**4.11 Deck: Home (running now, since you last looked, spent)** (wired)

- Control: static/js/apolloDeck.js:641-646 (Home button)
- Route: routes/apollo_routes.py:228 and :366 (tasks, approvals)
- Engine: static/js/apolloDeckModel.js:79-98 (home)
- Back to the board: static/js/apolloDeck.js:435-462 (_drawHome)
- Note: Spent reads 'Nothing spent on paid models' on any local model; 'since you last looked' is stamped once at mount (apolloDeck.js:625-626).

**4.12 Deck board: the plan** (half-wired)

- Control: static/js/apolloDeck.js:516-529
- Route: routes/apollo_routes.py:332 (GET /tasks/{id}/team)
- Engine: src/apollo/fleet.py:241-258 (team: goal plus delegated children)
- Back to the board: static/js/apolloDeckModel.js:47-53 planSteps
- Gap: 'Plan' is only the task tree. No plan is stored for a goal: the lead's one planning tool, update_plan, writes to a chat's docked plan and does nothing without an active plan (src/agent_loop.py:1863), and fleet has no plan action (src/apollo/fleet_tool.py:32). Until the model delegates, the plan is the goal's own title; steps are neither checkable nor clickable.
- Fix the trace proposed: Add a plan column (JSON steps) to ApolloTask and a fleet action 'plan' that writes it; make the lead's run call it first (server-required first step in runs.apollo_plan_parts), return it from fleet.team, and draw it as a checklist in apolloDeck._drawGoal.
- Now: Fixed. The plan is the lead's own steps as ticks.

**4.13 Deck board: on it now, spend line and the lead chat as a live signal** (half-wired)

- Control: static/js/apolloDeck.js:491-492 (budget line), :531-535 (On it now), :548-552 (lead chat)
- Route: routes/apollo_routes.py:273, :332, :340
- Engine: src/apollo/budget.py:103 (charge only billed); src/apollo/runs.py:276 run_tokens; src/task_scheduler.py:2266 run_steps
- Back to the board: static/js/apolloPaneModel.js:65-74 budgetLine; static/js/apolloTaskChat.js:171-201
- Gap: The header prints '0 tokens on paid models' for every local run by design, and that is the only token figure on the page. Run tokens and run steps exist in the engine but no /api/apollo route returns them. 'On it now' is state == working, not a live run. The lead chat gets its kickoff and answer only after the run ends (task_scheduler.py:6480-6495), so during a run it reads 'Nothing here yet'. A healthy run and a dead one look the same: Working, 0 tokens.
- Fix the trace proposed: In fleet.team add per member run:{status, started_at, tokens, last_step} from the hire's latest TaskRun (runs.run_tokens, scheduler.run_steps) and draw 'N tokens so far, step k: <tool>' in apolloDeck._drawGoal; word the budget line 'local model, not counted'.
- Now: Fixed. On it now is the live run, and the spend line counts tokens on any model. The lead's own chat still fills in when the run ends (row 5.17).

**4.14 Deck board: handoffs** (wired)

- Control: static/js/apolloDeck.js:537-546
- Route: routes/apollo_routes.py:332
- Engine: src/apollo/fleet.py:99 messages, :255
- Back to the board: static/js/apolloDeckModel.js:57-63 handoffs
- Note: Display is wired; rows exist only when a lead calls the fleet tool.

**4.15 Deck: Needs you column (questions and approvals answered in place)** (wired)

- Control: static/js/apolloDeck.js:358-386 (answer), :388-408 (Allow once / Deny)
- Route: routes/apollo_routes.py:325 (POST /tasks/{id}/answer); routes/task/task_routes.py:1078 (POST /api/tasks/{id}/runs/{run}/answer); list routes/apollo_routes.py:366
- Engine: routes/apollo_routes.py:286-318 _start -> src/apollo/runs.py:155 -> src/apollo/tool.py:172; approvals src/apollo/chat.py:126
- Back to the board: static/js/apolloDeck.js:376 toast + refresh, :410-431 redraw
- Note: Both answer paths reach the run. Defect: _drawNeeds rebuilds every row whenever the set of asks or approvals changes (apolloDeck.js:412-416), so an answer being typed is wiped when another task starts asking. Approval answers go through the Tasks router gate (routes/task/task_routes.py:555).

**4.16 Moving between main chat, a goal, a task report and a task chat with back paths** (half-wired)

- Control: static/js/apolloDeck.js:153 (goal card), :646 (Home), :391 and :426 (need title -> goal); static/js/apolloPane.js:666 (Back)
- Route: routes/apollo_routes.py:273, :332, :340
- Engine: none (navigation)
- Back to the board: static/js/apolloDeck.js:472 (_drawGoal); static/js/apolloPane.js:1292 (_openTask)
- Gap: Chat <-> goal works (the thread sits under the deck; Home returns). There is no path from the board to a task report or to a delegate's chat: plan steps are plain list items with no handler (apolloDeck.js:518-526), and the pane's task view is not exported (apolloPane.js exports only open/close/isOpen), so the deck cannot open it. Chat lines carry no link to their goal. Opening an Earlier chat leaves Apollo's page.
- Fix the trace proposed: Export openTask(id) from apolloPane.js and call it from a click on each .apo-step in apolloDeck._drawGoal (opening the pane), with the pane's Back returning to main.
- Now: Open.

**4.17 Composer under the deck is not clipped** (wired)

- Control: static/index.html:1763 (.chat-input-bar, direct child of #chat-container)
- Route: none
- Engine: none (CSS): static/cockpit.css:3252-3257 (deck flex 1 1 0, min-height 0), :3294 (input bar flex none)
- Back to the board: static/cockpit.css:3301
- Note: Read from CSS only, not rendered. The deck takes the leftover room and scrolls inside its three panels, so the composer keeps its height.
- Now: Still so after the split changed on 2026-12-02: the command line is `flex: none`, and the deck and the conversation are what give way. Measured in the browser test at 1440, 1920 and 1280 wide and at phone width.

**4.18 How much of the chat thread stays visible with the deck mounted** (half-wired)

- Control: static/index.html:1621 (#chat-history)
- Route: none
- Engine: none (CSS): static/cockpit.css:3295-3297 (max-height 22vh), :3298 (0 when the chat is empty)
- Back to the board: static/cockpit.css:495-496 (18px and 24px fade masks inside that box)
- Gap: The Apollo timeline is a strip of at most 22vh (about 170-200 px, roughly two short messages) and nothing lets the person grow it or fold the deck (mountDeck builds no such control, static/js/apolloDeck.js:620-714). Long replies and briefs are read through that strip.
- Fix the trace proposed: Add a fold control on the deck (class on #apollo-deck that sets flex 0 0 auto and hides board and needs) and let .chat-history take flex 1 while folded.
- Now: Fixed. The deck is as tall as what it holds, up to 40% of the page or the share the person drags the handle to, and the conversation has the rest: at 2522 by 1308 an idle deck went from 821px over a 288px conversation to 94px over 1009px. The conversation keeps its newest line as its box changes height. See *The deck and the conversation share the page*.

**4.19 New conversation** (half-wired)

- Control: static/js/apolloConversations.js:162 (New chat) -> :74
- Route: routes/apollo_routes.py:492 (POST /api/apollo/conversations/new)
- Engine: src/apollo/conversations.py:55-103
- Back to the board: static/js/apolloConversations.js:87-91 (drop cached settings, selectSession)
- Gap: The new chat opens and is recognised as Apollo's, but it is not in the page's session list (no loadSessions before selectSession), so the model picker reads 'Select model' although the server copied the model (static/js/modelPicker.js:1019-1021, :1099); picking one PATCHes the session but the label stays (modelPicker.js:846-848). The same missing meta makes the new chat the saved lastSessionId (static/js/sessions.js:2178-2185).
- Fix the trace proposed: In apolloConversations.startNewConversation (and apolloSpaces.switchTo) await sessions.loadSessions() before selectSession(out.session_id).
- Now: Open.

**4.20 Earlier conversations** (half-wired)

- Control: static/js/apolloConversations.js:164 (Earlier) -> :107
- Route: routes/apollo_routes.py:501 (GET /api/apollo/conversations/earlier)
- Engine: src/apollo/conversations.py:106-118
- Back to the board: static/js/apolloConversations.js:151 (selectSession)
- Gap: The list draws and a row opens, but the opened chat is neither crew.session_id nor a space chat, so assistant.js:446-459 treats it as an ordinary chat: Apollo's page comes down and that chat becomes the switch's 'last chat'. Earlier chats (folder 'Apollo · earlier') and space chats (folder 'Apollo') also appear in the control pane's Chats and the sidebar, which filter only folder 'Assistant' (static/js/apolloDeckModel.js:106, static/js/sessions.js:1321).
- Fix the trace proposed: Return the folder in the session meta and, in assistant.js _ensureHeaderAffordances, keep Apollo's page (read-only thread, 'Back to now' button) for folder 'Apollo · earlier'; exclude folders starting 'Apollo' in chatRows.
- Now: Open.

**4.21 The model Apollo's chat starts with on a fresh account** (half-wired)

- Control: static/index.html:1784 (model picker); pick handler static/js/modelPicker.js:843-858
- Route: routes/session_routes.py:626 (PATCH /api/session/{id}); refusal routes/chat_routes.py:1329
- Engine: src/task_scheduler.py:9734 and :9794-9798 (model copied once at seeding, run at startup app.py:2003 -> src/task_scheduler.py:9698); src/apollo/runs.py:76-97 apollos_model
- Back to the board: static/js/modelPicker.js:1099 ('Select model')
- Gap: The session's endpoint and model are copied once, when the account is seeded, from the scheduled-work chain (task, then Utility, then Default chat model). If none was set at that moment both stay empty and nothing fills them later (src/apollo/seed.py only renames). The picker then says 'Select model', a send is refused 'No model chosen for this chat', and apollos_model returns (None, None), so a goal's lead falls to the scheduled chain or stops with 'No model yet' and Needs you. The gear's Model field does not fix it.
- Fix the trace proposed: In routes/assistant_routes.py get_assistant_session and in runs.apollos_model, when the Apollo session has no model, resolve the person's Default chat model (settings.get_user_setting_pair default_*) or CrewMember.model, write it to the session row, and use it.
- Now: Open.

**4.22 Long work never blocks the composer** (wired)

- Control: static/index.html:1763 composer; static/js/apolloDeck.js:171 (Start it)
- Route: routes/chat_routes.py /api/chat_stream; routes/apollo_routes.py:258-261
- Engine: src/apollo/tool.py:166-181 (start_run) -> src/task_scheduler.py:9267-9275 (asyncio.create_task, returns True at once)
- Back to the board: static/js/apolloDeck.js:612-617 (5 s poll)

**4.23 Phone width: the deck and the pane as a full-screen sheet** (half-wired)

- Control: static/js/apolloDeck.js:291-298 (sidebarShowing false under 769px, pane stays in the deck); static/js/apolloView.js:64 (pane button)
- Route: none
- Engine: none (CSS): static/cockpit.css:3280-3287 (one column under 720px of container); static/style.css:51937-51943 (pane sheet), :51995-52002 (task chat sheet); dock skipped static/js/cockpitWorkspace.js:652
- Back to the board: static/cockpit.css:3427
- Gap: Deck and pane rules are in place. The Apollo bar has no phone rule beyond hiding two button labels: the 52px top bar must hold mark, name, space switcher, New, Earlier, pane, gear, the chat menu and the Chat/Apollo switch with 52px kept for the hamburger (cockpit.css:2445). By arithmetic that is about 270px of unshrinkable content in about 180px at 390 wide, so the bar's buttons overflow onto the switch. Not rendered here.
- Fix the trace proposed: In cockpit.css under max-width 720px hide .apo-bar-name and fold New chat, Earlier and settings into one menu button, or let .chat-top-bar wrap to two rows under html.apollo-view.
- Now: Fixed. Under 720px of deck, Apollo's bar is two rows with nothing overlapping, the deck is one column that scrolls as one with each panel whole, pressing a goal brings its board into view, and the pane is a full-screen sheet. Clicked through at 390 by 844 in the browser test. The orb still floats, as the vision describes it.

**4.24 Quality bar: placeControl observer, polling loops, redraws that wipe input** (half-wired)

- Control: static/js/apolloDeck.js:308-334 (placeControl), :336-354 (observer)
- Route: routes/apollo_routes.py:228, :366, :332 (polled)
- Engine: static/js/apolloDeck.js:558-617 (refresh, loop 5 s); static/js/apolloTaskChat.js:200 (8 s); static/js/apolloPane.js:1316-1322 (8 s, waits while typing)
- Back to the board: static/js/apolloDeck.js:410-431, :472-553
- Gap: The observer loop is closed: placeControl writes a class only when it changes, and no other watcher writes back. Remaining: (1) _drawNeeds wipes typed answers (apolloDeck.js:412-416); (2) _drawGoal's signature holds the whole task (476), so any change replaces the board: scroll jumps to top, the board's answer input is rebuilt empty (501-505) and the lead-chat textarea is detached and loses focus (481, 552); (3) _api has no timeout (77-91) and the next poll is set only after refresh settles (614-616), so one hung request stops the deck silently; (4) deck and pane poll in hidden tabs.
- Fix the trace proposed: In apolloDeck.refresh skip the redraw while an input or textarea inside the deck has focus (as apolloPane.js:1317 does), build the board signature from drawn fields only, and give _api an AbortController timeout.
- Now: Partly. A poll no longer wipes a typed answer or rebuilds the board (each part redraws alone), and a request that never answers is given up on so polling goes on. The deck and the pane still poll in a hidden tab.

**4.25 Control pane in the sidebar's place: Chats and Email sections** (wired)

- Control: static/js/apolloDeck.js:654-682 (sections), :265 (open chat), :658 (search), :671 and :680 (compose, inbox)
- Route: none (reads sessions.js getSessions and the sidebar's own #email-unread-dot)
- Engine: static/js/apolloDeck.js:236-239 (_press clicks the sidebar's own controls); static/js/apolloDeckModel.js:104-114
- Back to the board: static/js/apolloDeck.js:241-285 (_drawChats, _drawMail)
- Note: Both sections work. While docked, static/cockpit.css:3316 hides all of .sidebar-inner, so the Tools list (Agents, Tasks, Brain, Notes, Calendar, Library) and New chat are unreachable from Apollo's page unless the sidebar is tucked or the person switches to Chat. Chats is capped at 6 of the first cached page.

**4.26 closeFloatingTaskChats** (dead)

- Control: none
- Route: none
- Engine: static/js/apolloTaskChat.js:384
- Back to the board: none
- Gap: Exported and never called; popped-out task chats stay open (and keep polling every 8 s) after leaving Apollo.
- Fix the trace proposed: Call it from apolloView.leaveApolloView, or delete it if staying open is intended.
- Now: Open.

Notes from the trace of this area: Read-only audit of a frozen checkout of dev at cbdd32a; nothing was run in a browser, so layout rows (composer, phone bar) are from CSS arithmetic. Three findings line up with the known symptom on a local model. (1) 'Working, 0 tokens' is what the board prints for every local run: the only token figure is spent_tokens, which budget.charge fills for API-billed endpoints only, and no /api/apollo route returns run tokens or steps, so a healthy run and a dead one look identical. (2) 'The plan is just the goal' is structural: the board's Plan is the delegation tree from fleet.team and no plan is stored anywhere for a goal. (3) 'Nothing done on the workstation' from the deck's Start it follows from the form sending no lead spec, so the written lead gets the reading kit (web_search, web_fetch, read_file, ls, update_plan). Separately, Apollo's session model is copied once at account seeding and never re-resolved, and the gear's Model field writes a column the chat and goals do not read. Server-posted chat lines (Done, needs you, check-ins) are stored but never shown live, and their apollo_task_id is read by no JS. Kit, scheduler and model-call details beyond these hops belong to the other areas and were not traced further.

## 5. The control pane, the activity view and the task chat

| # | Feature | At cbdd32a | Now | Blocks a goal | Checked |
|---|---|---|---|---|---|
| 5.1 | Pane opens, closes, docks in the right column; header with name, avatar and what it is doing now | Wired | Wired |  | read |
| 5.2 | Call | Half-wired | Open |  | read |
| 5.3 | Text | Half-wired | Open |  | read |
| 5.4 | Computer card: workstation state, click opens the live screen | Wired | Wired |  | read |
| 5.5 | Computer card: live thumbnail | Missing | Open |  | read |
| 5.6 | Computer card: the same for the phone and the browser when they are up | Half-wired | Open |  | read |
| 5.7 | Devices with access state | Half-wired | Open |  | read |
| 5.8 | Activity, newest first, state dots, Show more, This space / All | Wired | Wired |  | read |
| 5.9 | Outputs list, each opening in place | Half-wired | Open |  | read |
| 5.10 | A run records what it made (files, commits, PRs, documents, screenshots) | Missing | Open |  | read |
| 5.11 | Activity view: click an activity, pane flips to its report, Back returns | Wired | Wired |  | read |
| 5.12 | Activity view: what it did, how long, and the run's real state | Half-wired | Partly | yes | run |
| 5.13 | Activity view: what it waits on and the approval it holds | Half-wired | Fixed |  | run |
| 5.14 | Activity view: the screen, live while running and last frames once done | Missing | Open |  | read |
| 5.15 | Start / Run again in the activity view | Half-wired | Fixed | yes | run |
| 5.16 | Task chat: embedded under the report, pop-out to float, several open, outlives the run | Wired | Wired |  | read |
| 5.17 | Task chat: steering a working run | Half-wired | Open |  | read |
| 5.18 | Task chat: starting a turn with the lead when no run is working | Wired | Wired |  | read |
| 5.19 | Task chat: Apollo gets one line | Half-wired | Fixed | yes | run |
| 5.20 | Needs you in the pane: questions, approvals, locked spaces | Wired | Wired |  | read |
| 5.21 | Needs you in the pane: just-do-it offers | Half-wired | Partly |  | run |
| 5.22 | Budget editor on a task | Wired | Wired |  | read |
| 5.23 | Spend line beside the budget | Half-wired | Fixed |  | run |
| 5.24 | Open loops | Half-wired | Open |  | read |
| 5.25 | Agents being made | Wired | Wired |  | read |
| 5.26 | Admin review section (approve, edit, reject, new version, roll back) | Wired | Wired |  | read |
| 5.27 | Rhythm view (briefings, check-ins, quiet hours) | Wired | Wired |  | read |
| 5.28 | Voice section (presets, dials, undo of a nudge) | Wired | Wired |  | run |
| 5.29 | Voice section: 'held its ground' line | Half-wired | Open |  | read |
| 5.30 | Orb section | Wired | Wired |  | read |
| 5.31 | About you -> What Apollo knows view | Wired | Wired |  | read |
| 5.32 | Phone width: the pane as a full-screen sheet | Wired | Wired |  | read |
| 5.33 | Pane refresh loop | Half-wired | Open |  | read |
| 5.34 | Quality bar: no duplicate labels, plain names | Half-wired | Partly |  | run |

**5.1 Pane opens, closes, docks in the right column; header with name, avatar and what it is doing now** (wired)

- Control: static/js/apolloView.js:102 (bar button -> _togglePane :64); dock tab static/js/cockpitWorkspace.js:97; orb static/js/apolloOrb.js:204
- Route: routes/apollo_routes.py:196 (GET /api/apollo/state)
- Engine: src/apollo/tasks.py:249 (status: counts ApolloTask rows; no scheduler involved)
- Back to the board: static/js/apolloPane.js:148 (_profile), :655 (_setStatus); dock seat static/js/cockpitWorkspace.js:188, dock header :175

**5.2 Call** (half-wired)

- Control: static/js/apolloPane.js:171 (_callButton)
- Route: static/js/voiceCall.js:954 (GET /api/stt/stats, /api/tts/stats)
- Engine: static/js/voiceCall.js:1167 (toggleVoiceCall) -> :1194 chat.sendSpokenTurn into the open Apollo chat
- Back to the board: static/js/voiceCall.js:1213 (toast why it ended); button label static/js/apolloPane.js:176
- Gap: Default settings have stt_provider "disabled" (src/settings.py:740), so the call ends at once with a toast (voiceCall.js:96-100, :960). The label is set by a 300 ms timer before the async start resolves (apolloPane.js:176), so it can read Call during a live call until the next 8 s redraw.
- Fix the trace proposed: apolloPane.js _callButton: read /api/stt/stats first and show Call as 'Set up voice' when provider is disabled; set the label from isVoiceCallActive after awaiting the start (make toggleVoiceCall return the start promise).
- Now: Open.

**5.3 Text** (half-wired)

- Control: static/js/apolloPane.js:160
- Route: none
- Engine: none (focuses #message; the turn is the normal chat send)
- Back to the board: static/js/apolloPane.js:161-162
- Gap: Works docked or floating. At phone width the pane is a fixed full-viewport sheet (static/style.css:51938-51943) over the composer, so focusing #message shows nothing.
- Fix the trace proposed: apolloPane.js Text handler: when matchMedia('(max-width:768px)') matches, closeApolloPane() before focusing the composer.
- Now: Open.

**5.4 Computer card: workstation state, click opens the live screen** (wired)

- Control: static/js/apolloPane.js:297 (_computerSection), click :304
- Route: routes/workstation_routes.py:281 (GET /api/workstation/status)
- Engine: src/workstation_access.py:1018 (status_for probes the daemon)
- Back to the board: static/js/apolloPane.js:311-314; static/js/workstationScreen.js:1485 (openWorkstationScreen)

**5.5 Computer card: live thumbnail** (missing)

- Control: none
- Route: routes/workstation_routes.py:606 (GET /api/workstation/screen, one frame; used only by the screen window)
- Engine: none
- Back to the board: none
- Gap: The card is a dot, the word Workstation, a state word and a sentence (apolloPane.js:308-314). No image is ever requested or drawn. State is only up/down/off; it does not say whether an agent is using it.
- Fix the trace proposed: apolloPane.js _computerSection: when state is up, fetch /api/workstation/screen with if_none_match and draw the frame as an <img> in the card.
- Now: Open.

**5.6 Computer card: the same for the phone and the browser when they are up** (half-wired)

- Control: static/js/apolloPane.js:344-349 (phone, as a Devices row only)
- Route: routes/workstation_routes.py:882 (GET /api/workstation/phone); browser routes :752, :785 never called
- Engine: routes/workstation_routes.py:887 (client.phone status)
- Back to the board: static/js/apolloPane.js:346
- Gap: The phone is a text row under Devices with no thumbnail and no card. The browser has no row or card anywhere in the pane; nothing in apolloPane.js asks /api/workstation/browser.
- Fix the trace proposed: apolloPane.js: add phone and browser cards to _computerSection from /api/workstation/phone and /api/workstation/browser (frame), each opening phoneWindow.openPhone / browserWindow.openAgentBrowser.
- Now: Open.

**5.7 Devices with access state** (half-wired)

- Control: static/js/apolloPane.js:321 (_devicesSection)
- Route: routes/workstation_routes.py:281, :882
- Engine: src/workstation_access.py:1018
- Back to the board: static/js/apolloPane.js:341-348
- Gap: Rows show only a run word (Running, Stopped, Off, Not available to you). Who holds the mouse (GET /api/workstation/control, routes/workstation_routes.py:636) and whether agents may use the desktop (GET /computer-use :400) are never asked. No browser row. The workstation is listed twice (Computer and Devices).
- Fix the trace proposed: apolloPane.js _drawMain: also fetch /api/workstation/control and /computer-use and print 'You have control' / 'Agent may use it' on each device row; drop the duplicate workstation row.
- Now: Open.

**5.8 Activity, newest first, state dots, Show more, This space / All** (wired)

- Control: static/js/apolloPane.js:371 (_activitySection), toggle :354, Show more :399
- Route: routes/apollo_routes.py:228 (GET /api/apollo/tasks?space=)
- Engine: src/apollo/tasks.py:141 (list_for; rows are ApolloTask rows)
- Back to the board: static/js/apolloPane.js:381-396; sort static/js/apolloPaneModel.js:31

**5.9 Outputs list, each opening in place** (half-wired)

- Control: static/js/apolloPane.js:407 (_outputsSection)
- Route: routes/apollo_routes.py:228
- Engine: src/apollo/runs.py:347-359 (outcome = first line of the lead's report)
- Back to the board: static/js/apolloPane.js:412-416
- Gap: An output today is a done task's one-line outcome (apolloPaneModel.js:47-53, 600 chars at most). Clicking it opens the task view; there is no file, commit, PR, document or screenshot to open in place.
- Fix the trace proposed: After outputs are recorded (next row), render each by kind in _outputsSection with its own opener (document pane, file viewer, link).
- Now: Open.

**5.10 A run records what it made (files, commits, PRs, documents, screenshots)** (missing)

- Control: none
- Route: none
- Engine: src/agents/runtime.py:409 (build_report keeps only tool names read/wrote, never artifacts)
- Back to the board: none
- Gap: ApolloTask has no outputs field (core/database.py:2047-2093); report_landed stores one outcome line (src/apollo/runs.py:359). Nothing in src/apollo records a path, commit, PR, document id or frame.
- Fix the trace proposed: Add outputs JSON to ApolloTask; fill it in runs.report_landed from the run's steps (write_file paths, create_document ids, git/gh commands, screenshots); return it in tasks.to_dict.
- Now: Open.

**5.11 Activity view: click an activity, pane flips to its report, Back returns** (wired)

- Control: static/js/apolloPane.js:393 -> :1292 (_openTask); Back :666
- Route: routes/apollo_routes.py:273 (GET task), :332 (team)
- Engine: src/apollo/tasks.py:59 (get); src/apollo/fleet.py:241 (team)
- Back to the board: static/js/apolloPane.js:739-804 (_drawTask)

**5.12 Activity view: what it did, how long, and the run's real state** (half-wired)

- Control: static/js/apolloPane.js:756-761 (only brief, next step, lead, outcome)
- Route: routes/agent_routes.py:133-159 (hire's runs: status, started/finished, report, said) and routes/task/task_routes.py:1795; neither is called by any apollo*.js
- Engine: src/task_scheduler.py:6734 (_record_run_step); src/agents/runtime.py:737 (record_report)
- Back to the board: none
- Gap: The view never reads the run. Working and '<lead> is on it.' are written by runs.prepare before the run is queued (src/apollo/runs.py:223) and change only when a report lands or the run errors. Steps, duration, model and tokens are recorded and never shown, so a queued, parked, stopped or restart-aborted run reads Working with nothing moving (report_failed's only caller is the error branch, src/task_scheduler.py:4849).
- Fix the trace proposed: apolloPane.js _drawTask: fetch /api/agents/hires/{task.hire_id} and draw the newest run's status, elapsed time, last steps and report summary; add run_tokens (src/apollo/runs.py:276) to that answer. Call runs.report_failed from the aborted branch too (src/task_scheduler.py:4547).
- Now: Partly. The goal's view reads the run's real state (Working, Waiting for your OK, Waiting for room, asking), its plan as ticks and its tokens so far. The run's steps and elapsed time are on the board, not in this view.

**5.13 Activity view: what it waits on and the approval it holds** (half-wired)

- Control: static/js/apolloPane.js:762-767 (question only); approval row exists only in the main view :215
- Route: routes/apollo_routes.py:366 (GET /api/apollo/approvals)
- Engine: src/apollo/chat.py:126 (waiting_approvals)
- Back to the board: none in the task view
- Gap: _drawTask never asks for approvals, so a task whose run is parked on a card shows Working with no card. The header also stays Working: tasks.status counts task rows only (src/apollo/tasks.py:249-279) and parking does not touch the ApolloTask.
- Fix the trace proposed: apolloPane.js _drawTask: fetch /api/apollo/approvals, keep those with task_id === task.id, append _approvalRow. routes/apollo_routes.py state(): mark status needs_you when chat.waiting_approvals is not empty.
- Now: Fixed. The view says "Waiting for your OK" and holds the card itself, its lead's or a teammate's, with Allow and Deny.

**5.14 Activity view: the screen, live while running and last frames once done** (missing)

- Control: none
- Route: none (GET /api/workstation/screen exists at routes/workstation_routes.py:606, unused here)
- Engine: none
- Back to the board: none
- Gap: The task view has no screen element, and no frames are kept per run.
- Fix the trace proposed: apolloPane.js _drawTask: while task.state is working, draw /api/workstation/screen frames (or embed the workstation window); keep the last few frames per run in runs.report_landed for the done view.
- Now: Open.

**5.15 Start / Run again in the activity view** (half-wired)

- Control: static/js/apolloPane.js:772-780; verb static/js/apolloPaneModel.js:90
- Route: routes/apollo_routes.py:320 (POST /tasks/{id}/start)
- Engine: src/apollo/runs.py:155 (prepare) -> src/apollo/tool.py:172 (start_run -> run_task_now)
- Back to the board: static/js/apolloPane.js:777 (toast), redraw
- Gap: Start on a not-started task works. A done task still shows Run again, which the server always refuses (runs.py:164). A task that reads Working with a hire shows no button at all, so a goal whose run was stopped or aborted by a restart cannot be restarted from the pane.
- Fix the trace proposed: apolloPaneModel.js runVerb: return '' for done; return 'Run again' for working when the newest run is not queued/running/waiting (needs the run status from the row above).
- Now: Fixed. Stop while anyone on the goal works, Run again and Mark done when it asks, and nothing on a done goal.

**5.16 Task chat: embedded under the report, pop-out to float, several open, outlives the run** (wired)

- Control: static/js/apolloPane.js:782-803 (embed, Pop out chat); static/js/apolloTaskChat.js:336 (popOutTaskChat)
- Route: routes/apollo_routes.py:340 (GET /tasks/{id}/chat); routes/history/history_routes.py:523
- Engine: src/apollo/chat.py:68 (task_chat: the hire's ScheduledTask.session_id)
- Back to the board: static/js/apolloTaskChat.js:137-155 (_drawLines)

**5.17 Task chat: steering a working run** (half-wired)

- Control: static/js/apolloTaskChat.js:264-276 (_send tries POST /api/chat/steer/{session})
- Route: routes/chat_routes.py:4276
- Engine: routes/chat_routes.py:4337 (agent_runs.is_steerable gate); agent_runs.start is called only at routes/chat_routes.py:4213
- Back to the board: none
- Gap: A lead's run is a scheduled run (src/task_scheduler.py:6703) and is never registered in agent_runs, so steer always answers 409 no_active_run. The words then start a second, parallel summoned turn in the same chat (apolloTaskChat.js:277-280); the running lead never gets them. The chat is also empty while the run works: its prompt and answer are written only on delivery (src/task_scheduler.py:6391).
- Fix the trace proposed: src/task_scheduler.py _run_agent_loop: register the session as a steerable run in src/agent_runs.py for the life of the loop (clear in finally), so submit_steer is accepted and consume_steers_for_round (src/agent_loop.py:10512) reads it; write the kickoff line into the chat when the run starts.
- Now: Open.

**5.18 Task chat: starting a turn with the lead when no run is working** (wired)

- Control: static/js/apolloTaskChat.js:277-281, stream :203
- Route: routes/chat_routes.py:1899 (agent field of POST /api/chat_stream)
- Engine: routes/chat_routes.py:2717-2730 (summon, src/agents/summon.py:90) -> :3758 (agent loop)
- Back to the board: static/js/apolloTaskChat.js:225 (deltas), approval buttons :157

**5.19 Task chat: Apollo gets one line** (half-wired)

- Control: static/js/apolloTaskChat.js:82 (_tellApollo), called :301
- Route: routes/apollo_routes.py:347 (POST /tasks/{id}/said)
- Engine: src/apollo/chat.py:108 (post_line -> core/session_manager.py:243 add_message)
- Back to the board: none
- Gap: The line is saved into the person's top Apollo chat (src/apollo/chat.py:97), but nothing tells the browser and the open chat is never re-read, so it shows only after the chat is reopened. A task in a space posts to the top chat, not its space's. The same post_line carries the Done and needs-you lines (src/task_scheduler.py:6385).
- Fix the trace proposed: src/apollo/chat.py post_line: post to spaces.chat_for(task.space_id) and stamp a last_line_at; return it from GET /api/apollo/state; in apolloDeck.js poll, re-read the open Apollo chat (sessions.selectSession of the current id) when it changes.
- Now: Fixed. Right chat, and drawn in the open thread on the next poll.

**5.20 Needs you in the pane: questions, approvals, locked spaces** (wired)

- Control: static/js/apolloPane.js:271 (_needsSection), answer :185, approval :215, locked :277
- Route: routes/apollo_routes.py:325 (answer), :366 (approvals), :416 (spaces); routes/task/task_routes.py:1078 (approval answer)
- Engine: src/apollo/tasks.py:232 -> src/apollo/runs.py:155 -> src/apollo/tool.py:172; approvals src/task_scheduler.py:5936 (park), :5180 (answer_question)
- Back to the board: static/js/apolloPane.js:628-630, toast :203 / :226

**5.21 Needs you in the pane: just-do-it offers** (half-wired)

- Control: static/js/apolloPane.js:236 (_offerRow), :253 (Apollo just does)
- Route: routes/apollo_routes.py:549, :557, :573
- Engine: src/apollo/trust.py:74 (record, called at routes/task/task_routes.py:1169); auto-answer src/task_scheduler.py:5986
- Back to the board: static/js/apolloPane.js:629, :647
- Gap: An offer is earned only for a task that has a kind (trust.py:79-82). The deck's goal form sends none (static/js/apolloDeck.js:186) and the pane has no kind field, so only a task Apollo's model created with kind can ever earn one. Part 1 also lists this feature as not yet confirmed.
- Fix the trace proposed: src/apollo/tasks.py create: when kind is empty, set it server-side (for example goal_lead.role_name(title, brief)).
- Now: Partly. Kept, by the owner's decision of 2026-11-26, with a switch under "Apollo just does": "Offer to just do it", on by default. A goal started from the form still has no kind, so it cannot earn an offer (row 8.22).

**5.22 Budget editor on a task** (wired)

- Control: static/js/apolloPane.js:670 (_budgetEditor)
- Route: routes/apollo_routes.py:279 (PATCH /tasks/{id})
- Engine: src/apollo/tasks.py:204 -> src/apollo/budget.py:55; enforced at start src/apollo/runs.py:185
- Back to the board: static/js/apolloPane.js:672, toast :689

**5.23 Spend line beside the budget** (half-wired)

- Control: static/js/apolloPane.js:672
- Route: routes/apollo_routes.py:273
- Engine: src/apollo/runs.py:332-336 (charged only in report_landed); src/apollo/budget.py:97
- Back to the board: static/js/apolloPaneModel.js:65-74
- Gap: spent_tokens moves only when a run lands with a report on a paid endpoint. A run that errors or is stopped is never charged (report_failed, runs.py:111), nothing checks the budget mid-run, and on a local model the line always reads 0 tokens on paid models. That is the 0 tokens the person sees; it is not a measure of model activity.
- Fix the trace proposed: src/apollo/runs.py report_failed: charge run_tokens too. Show the live run's tokens (runs.run_tokens) as its own line in the task view.
- Now: Fixed. "Tokens so far" counts every model; a failed or stopped run's paid tokens are charged as they are spent.

**5.24 Open loops** (half-wired)

- Control: static/js/apolloPane.js:580 (_loopsSection)
- Route: routes/apollo_routes.py:374, :381
- Engine: src/apollo/notebook.py:26 (add), called only from src/apollo/tool.py:113
- Back to the board: static/js/apolloPane.js:642
- Gap: An open loop exists only if Apollo's model calls the apollo tool's note action with kind open_loop (the default kind is working). No server rule writes one, so the section is normally absent. GET /state also returns open_loops (apollo_routes.py:205), which the pane ignores and fetches again.
- Fix the trace proposed: Write an open_loop note server-side in runs.report_failed and runs.did_not_start; in apolloPane.js use state.open_loops and drop the second request.
- Now: Open.

**5.25 Agents being made** (wired)

- Control: static/js/apolloPane.js:423 (_madeSection), Try again :433
- Route: routes/apollo_routes.py:581, :588
- Engine: src/apollo/fleet_tool.py:93 (propose_agent) -> src/apollo/gaps.py:101, build :383
- Back to the board: static/js/apolloPane.js:638

**5.26 Admin review section (approve, edit, reject, new version, roll back)** (wired)

- Control: static/js/apolloPane.js:532 (_reviewSection), :454, :493
- Route: routes/apollo_routes.py:597-648
- Engine: src/apollo/gaps.py:470 (waiting), :491 (approve), :530 (edit), :550 (reject), :561 (published)
- Back to the board: static/js/apolloPane.js:640

**5.27 Rhythm view (briefings, check-ins, quiet hours)** (wired)

- Control: static/js/apolloPane.js:1102 (link), :1180 (_drawRhythm)
- Route: routes/apollo_routes.py:507, :514
- Engine: src/apollo/rhythm.py:294 (save writes ScheduledTask rows; run at src/task_scheduler.py:6051-6059, :6139)
- Back to the board: static/js/apolloPane.js:1205-1287

**5.28 Voice section (presets, dials, undo of a nudge)** (wired)

- Control: static/js/apolloPane.js:1124 (_voiceSection)
- Route: routes/apollo_routes.py:524, :537, :543
- Engine: src/apollo/voice.py:140, :226; read into each turn at src/apollo/frame.py:110
- Back to the board: static/js/apolloPane.js:1137-1173
- Now: The section now holds the switch "Let Apollo adjust its voice" above the list of nudges (row 7.9).

**5.29 Voice section: 'held its ground' line** (half-wired)

- Control: static/js/apolloPane.js:1176
- Route: routes/apollo_routes.py:533
- Engine: src/apollo/pushback.py:196 (fit_for reads rows); rows are written only by the command line at src/apollo/pushback.py:204
- Back to the board: static/js/apolloPaneModel.js:343
- Gap: Nothing in the app runs the pushback measure, so the line always says it has not been measured unless someone ran the module by hand.
- Fix the trace proposed: Add POST /api/apollo/voice/measure that runs pushback.run on the talk model and writes the row; a button beside the line.
- Now: Open.

**5.30 Orb section** (wired)

- Control: static/js/apolloPane.js:1113 (_orbSection)
- Route: none (kept in this browser)
- Engine: static/js/apolloOrb.js:64-69
- Back to the board: static/js/apolloOrb.js:68 (_sync)

**5.31 About you -> What Apollo knows view** (wired)

- Control: static/js/apolloPane.js:649-651 -> :872 (_drawKnows), row actions :813
- Route: routes/apollo_routes.py:386-412
- Engine: src/apollo/knows.py:175, :131, :196, :210, :226
- Back to the board: static/js/apolloPane.js:909-924

**5.32 Phone width: the pane as a full-screen sheet** (wired)

- Control: static/js/apolloView.js:102
- Route: none
- Engine: static/js/cockpitWorkspace.js:654 (no dock at 768px and under)
- Back to the board: static/style.css:51938-51943 (pane sheet), :51995-52001 (task chat sheet)

**5.33 Pane refresh loop** (half-wired)

- Control: static/js/apolloPane.js:1298 (_refresh), REFRESH_MS = 8000 at :38
- Route: static/js/apolloPane.js:607-620 (12 requests per main-view refresh; task view 3 at :740, plus the chat's history poll every 8 s, static/js/apolloTaskChat.js:36)
- Engine: src/workstation_access.py:1067-1076 (each refresh makes two workstation daemon calls, 10 s timeout at :157) and routes/workstation_routes.py:887 (one phone call)
- Back to the board: static/js/apolloPane.js:621-652 (whole body rebuilt), error :1308-1313
- Gap: The draw waits for all 12 (Promise.all), so a slow workstation probe holds the whole pane, blank on first open. state, tasks and notebook have no catch: if any one fails the whole body is wiped to one error line. Non-admins get a 403 from /agents/review every refresh. The rebuild destroys an open select and any typed but unfocused input; only a focused input or textarea postpones it (:1317). It keeps polling in a hidden tab.
- Fix the trace proposed: apolloPane.js _drawMain: draw from state+tasks first and fill the other sections as each lands (per-section catch); fetch workstation and phone on a slower timer; ask /agents/review only when /state says admin; skip the tick when document.hidden or a select in the pane is focused.
- Now: Open.

**5.34 Quality bar: no duplicate labels, plain names** (half-wired)

- Control: static/js/apolloPane.js:120 (status line), :155 (same words in the profile), static/js/cockpitWorkspace.js:178 (same words in the dock header)
- Route: routes/apollo_routes.py:225 (lead_name is sent)
- Engine: none
- Back to the board: static/js/apolloPane.js:759
- Gap: Docked, 'Working on N' shows three times. The workstation is listed under Computer and again under Devices. The task view prints the lead's raw id (goal-<20 hex>) because it reads task.lead_agent, not task.lead_name. Needs you is drawn in both the deck and the pane.
- Fix the trace proposed: apolloPane.js: _fact('Lead', task.lead_name \|\| task.lead_agent); drop .apo-now from _profile; drop the workstation row from _devicesSection.
- Now: Partly. The docked pane no longer says what Apollo is doing three times, and the goal's view names its lead by name. The workstation is still listed under Computer and under Devices (a test pins that list), and Needs you is in both the deck and the pane on purpose.

Notes from the trace of this area: 1) The pane and the deck draw ApolloTask rows only; neither ever reads the run behind a goal. 'Working' is set in runs.prepare (src/apollo/runs.py:223) before the run is queued, and only a landed report, an errored run (src/task_scheduler.py:4849) or run_task_now answering False move it. A run that is stopped, or aborted by the restart sweep (src/task_scheduler.py:2841), tells Apollo nothing, so the goal reads Working for good. 2) The '0 tokens' in the symptom is the budget line: paid endpoints only, charged when a report lands, always 0 on a local model. 3) Lines Apollo posts (Done, needs you, 'You told the lead') go through chat.post_line into the top Apollo chat with no push and no re-read by the open chat; I found no reader in static/js/chat.js, sessions.js or apolloDeck.js. 4) While a lead's first run works, its task chat is empty: prompt and answer are written on delivery only. 5) For other areas: a goal lead's default kit is web_search, web_fetch, read_file, ls, update_plan (src/apollo/goal_lead.py:47), so no shell or workstation tool unless Apollo's spec asks for one. 6) Voice nudges with one-tap undo and just-do-it offers are both built, though Part 1 says neither is confirmed. 7) Load: pane 12 requests per 8 s plus deck 4 per 5 s, with three workstation daemon calls per pane refresh. 8) Not run in a browser: phone-width and scroll behaviour are read from CSS and code only.

## 6. Spaces

| # | Feature | At cbdd32a | Now | Blocks a goal | Checked |
|---|---|---|---|---|---|
| 6.1 | Switcher at the top of the Apollo chat; making a space; sub-spaces | Wired | Wired |  | read |
| 6.2 | Switcher in the pane header | Half-wired | Open |  | read |
| 6.3 | Each space has its own chats | Wired | Wired |  | read |
| 6.4 | Each space has its own tasks and goals | Wired | Wired |  | read |
| 6.5 | A space goal's one line back (Done / Needs you / run stopped / 'You told the lead') in that space's Apollo chat | Half-wired | Fixed | yes | run |
| 6.6 | Each space has its own notebook | Wired | Wired |  | read |
| 6.7 | Each space has its own memory scope | Half-wired | Partly |  | read |
| 6.8 | Each space has its own files | Missing | Open |  | read |
| 6.9 | local_only enforced when a goal's lead starts (runs.prepare) and on a delegate run | Wired | Wired |  | read |
| 6.10 | local_only enforced on a chat turn (the space's chat, a task's chat) | Half-wired | Partly |  | read |
| 6.11 | Airgap: a sealed space shares nothing in or out | Half-wired | Fixed |  | read |
| 6.12 | Grants: give read-only memory or outcomes from another space; revoke | Wired | Wired |  | read |
| 6.13 | Grants: the uses log | Half-wired | Open |  | read |
| 6.14 | The space of a chat session scopes the apollo tool and the frame Apollo is told | Wired | Wired |  | read |
| 6.15 | The pane follows a space change; pane 'This space / All' toggle | Wired | Wired |  | read |
| 6.16 | The deck follows a space change; the deck's All spaces view | Half-wired | Open |  | read |
| 6.17 | Sealed spaces show only counts | Wired | Wired |  | read |
| 6.18 | Moving a task between spaces | Half-wired | Open |  | read |
| 6.19 | The rules for deleting a space | Half-wired | Open |  | read |
| 6.20 | The space context view in the pane | Wired | Wired |  | read |
| 6.21 | New conversation inside a space | Wired | Wired |  | read |
| 6.22 | Example spaces from Part 1 (Market Sniper, CyberKnox, Home) | Missing | Open: your call |  | read |
| 6.23 | Apollo makes or switches a space when asked in chat or by voice (a tool call) | Missing | Open |  | read |

**6.1 Switcher at the top of the Apollo chat; making a space; sub-spaces** (wired)

- Control: static/js/apolloView.js:111 (bar switcher); static/js/apolloSpaces.js:174 (pick), :205 (New space form, 'Inside X' and 'Airgapped' boxes)
- Route: routes/apollo_routes.py:433 (POST /spaces), :484 (POST /spaces/{id}/chat), :416 (GET /spaces)
- Engine: src/apollo/spaces.py:179 (create, depth 4, unique among siblings), :405 (chat_for)
- Back to the board: static/js/apolloSpaces.js:113 (selectSession) -> static/js/assistant.js:449-460 (noteSpace) -> apolloSpaces.js:152 (label)
- Note: Works. Caveats: the bar names the top layer 'All spaces' though it is only the top layer (see deck row); 'local models only' cannot be set at creation, only later in About this space.

**6.2 Switcher in the pane header** (half-wired)

- Control: static/js/apolloPane.js:115-116 (switcher appended to the pane's .modal-header)
- Route: routes/apollo_routes.py:484
- Engine: src/apollo/spaces.py:405
- Back to the board: none when docked
- Gap: The pane docks by default (apolloView.js:71-75; index.html:3 class=cockpit) and static/cockpit.css:1328 sets a docked modal's .modal-header to display:none, so the pane's switcher is never drawn; the dock's own header (static/js/cockpitWorkspace.js:175-183) shows only title and status. It appears only when the pane is floated.
- Fix the trace proposed: In apolloPane._build put switcher.el beside the status line (outside .modal-header), or mount Sp.createSwitcher() in cockpitWorkspace's pane header for key 'apollo'.
- Now: Open.

**6.3 Each space has its own chats** (wired)

- Control: static/js/apolloSpaces.js:106 (switchTo opens the space's chat)
- Route: routes/apollo_routes.py:484
- Engine: src/apollo/spaces.py:405-435 (one Apollo chat per space, made on first open); routes/chat_routes.py:2766 (frame per chat)
- Back to the board: static/js/apolloSpaces.js:113
- Note: Works: one Apollo chat per space plus task chats. Caveats: Earlier lists every space's old chats together (src/apollo/conversations.py:106-114 has no space filter); the deck's Chats rail is every generic chat (static/js/apolloDeck.js:250).

**6.4 Each space has its own tasks and goals** (wired)

- Control: static/js/apolloDeck.js:186 (goal form sends space_id) ; or the apollo tool from the space's chat
- Route: routes/apollo_routes.py:242 (POST /tasks); src/agent_tools/__init__.py:80 -> src/apollo/tool.py:80-85
- Engine: src/apollo/tasks.py:86,113 (space on the row), :123 (_in_spaces filter); src/apollo/runs.py:155 (prepare) -> src/apollo/tool.py:181 (run_task_now); delegates keep the space src/apollo/fleet.py:206,355
- Back to the board: static/js/apolloDeck.js:566 (rail/board by ?space=); static/js/apolloPane.js:609
- Note: Works for the board. The result line is the break: see next row.

**6.5 A space goal's one line back (Done / Needs you / run stopped / 'You told the lead') in that space's Apollo chat** (half-wired)

- Control: none (server-side, after a run)
- Route: src/task_scheduler.py:6350 (report_landed), :4849 (report_failed); routes/apollo_routes.py:361 (task_said)
- Engine: src/apollo/runs.py:377-380 -> src/apollo/chat.py:107-122 (post_line)
- Back to the board: Apollo's main (top) chat only: src/apollo/chat.py:116 uses apollo_session_id = crew.session_id
- Gap: post_line ignores the task's space: every line lands in the top-layer chat, so a goal stated in a space's chat never reports back there. For an airgapped space it carries the title, outcome and up to 160 chars the person typed across the edge. Only affects goals started inside a space; top-layer goals are fine.
- Fix the trace proposed: Give chat.post_line a space_id and resolve the chat with spaces.chat_for(db, owner, space_id); pass task.space_id from runs.report_landed, runs.report_failed and apollo_routes.task_said.
- Now: Fixed. Every line goes to the chat of the goal's space.

**6.6 Each space has its own notebook** (wired)

- Control: apollo tool 'note' from the space's chat (src/apollo/tool.py:113); Settled/Drop buttons static/js/apolloPane.js:591
- Route: src/agent_tools/__init__.py:80; routes/apollo_routes.py:374, :381
- Engine: src/apollo/notebook.py:37-38 (space on the note), :63-81 (filter); src/apollo/frame.py:142-145
- Back to the board: static/js/apolloPane.js:610 (open loops for the space)
- Note: Works. A 'memory' grant is documented as covering the notebook (spaces.py:17) but frame._granted reads only Brain lines.

**6.7 Each space has its own memory scope** (half-wired)

- Control: static/js/apolloPane.js:901 (tell Apollo), :874 (What Apollo knows, ?space=); apollo tool remember
- Route: routes/apollo_routes.py:386-412 (_where -> scope); src/apollo/tool.py:122-140
- Engine: src/apollo/knows.py:131-172 (apollo_space key, sealed store :61-75); src/apollo/frame.py:125,162
- Back to the board: static/js/apolloPane.js:874
- Gap: The scope is honoured only by Apollo's own readers. Nothing outside src/apollo knows the apollo_space key: generic Brain recall loads every entry of the owner into every turn (src/chat_processor.py:365, on by default routes/chat_helpers.py:1043), so space A's lines reach space B's chat and plain Chat; and auto memory extraction (routes/chat_helpers.py:1749 -> services/memory/memory_extractor.py:819) writes facts from any space's chat, airgapped ones included, into the general Brain with no space key. A lead's run gets no space memory at all (runs.py:255-273).
- Fix the trace proposed: In routes/chat_routes.py, when frame.apollo_session_for(session) is found, pass no_memory=True to build_chat_context and allow_background_extraction=False to run_post_response_tasks (the frame already carries the scoped lines); or filter entries carrying apollo_space in ChatProcessor.
- Now: Partly. An airgapped space's chats give nothing to the shared memory and take nothing from it (`B2954`). Spaces that are not airgapped share the general Brain.

**6.8 Each space has its own files** (missing)

- Control: none
- Route: none
- Engine: none
- Back to the board: none
- Gap: No file, workspace or document code reads a space (grep: only routes/chat_routes.py, routes/apollo_routes.py, core/database.py mention spaces outside src/apollo). Grant scopes are memory and outcomes only (src/apollo/spaces.py:43) though ApolloGrant's docstring names files (core/database.py:2144). Only a task's Outputs follow its space, because the task does.
- Fix the trace proposed: Smallest: a per-space folder under the person's workspace, set as the run's workspace in src/agents/runtime.plan_for_task when the Apollo task has a space_id, and a 'files' grant scope in spaces.SCOPES.
- Now: Open.

**6.9 local_only enforced when a goal's lead starts (runs.prepare) and on a delegate run** (wired)

- Control: static/js/apolloPane.js:1010-1012 (Local models only switch); go: static/js/apolloDeck.js:186
- Route: routes/apollo_routes.py:452 (set), :256/:300 (prepare on create/start/answer); src/apollo/tool.py:91,100; src/apollo/fleet_tool.py:80 (delegate/ask)
- Engine: src/apollo/runs.py:177-184 (billed endpoint in a local-only scope -> Needs you, no run); src/apollo/runs.py:299 (prepare_all for the fleet's next runs); pin model src/apollo/spaces.py:157,257
- Back to the board: task goes Needs you with the LOCAL_ONLY sentence (runs.py:182), shown in the deck's Needs you
- Note: Holds at start. It checks the URL prepare is handed or the space chat's, not the route the scheduler finally resolves (src/task_scheduler.py:6088-6093, _usable_route :9034 has no local-only check); when the space's chat names no model the run takes the install's default chain unchecked beyond prepare's guess (runs.py:171-176).

**6.10 local_only enforced on a chat turn (the space's chat, a task's chat)** (half-wired)

- Control: the composer in the space's chat or a task chat
- Route: routes/chat_routes.py:2734-2753
- Engine: src/apollo/spaces.py:455-481 (local_only_for_session, require_local)
- Back to the board: HTTP 409 with the LOCAL_ONLY sentence
- Gap: Only the selected model is checked. Not covered: (1) side jobs after the turn (title, memory, skill extraction) run on the Background Tasks / Utility model if an admin set one, which may be paid (src/task_endpoint.py:25-39 via routes/chat_helpers.py:1757); (2) fallback candidates are not filtered (routes/chat_routes.py:3053, :3793; off by default); (3) an earlier conversation of the space loses the pin, since only the space's current chat or a task chat matches (spaces.py:463-468) and its composer still works; (4) the check fails open on any error (chat_routes.py:2753) and is skipped in Nobody mode (:2734).
- Fix the trace proposed: Return the pin from the check and use it for the whole turn: drop billed candidates in build_foreground_model_candidates and skip/redirect side jobs in run_post_response_tasks; keep the earlier chats linked to the space (a space_id on the filed session) so local_only_for_session still finds them.
- Now: Partly. An earlier conversation of the space keeps the pin (`B2954`). Side jobs and fallbacks are as described.

**6.11 Airgap: a sealed space shares nothing in or out** (half-wired)

- Control: static/js/apolloPane.js:1006-1009 (Airgapped switch)
- Route: routes/apollo_routes.py:450
- Engine: src/apollo/spaces.py:226-254 (set_airgap revokes grants, moves lines to the sealed store), :133-159 (scope stops at the edge)
- Back to the board: lock icon static/js/apolloSpaces.js:155; pane static/js/apolloPane.js:564
- Gap: Holds for Apollo's own records (tasks, notes, lines, grants, frame, All view). Leaks around it: run result lines and task-chat lines go to the top chat (chat.py:107); auto memory extraction copies the sealed chat's facts to the general Brain and generic recall brings general Brain in (chat_helpers.py:1749, chat_processor.py:365); a lead's fleet propose_agent sends need/why out to the gap builder and admin review (fleet_tool.py:93-96, gaps.py has no space check); search_chats/read_chat from any other chat can read the sealed chat.
- Fix the trace proposed: Fix the post_line and memory rows above; refuse propose_agent in fleet_tool._do when spaces.edge_of the task's space is set.
- Now: Fixed (`B2954`). Memory extraction, recall, skills, search, reading other chats, sharing, forks, scheduled runs and `propose_agent` ask for the edge. What a person asks to be saved to their notes, calendar or documents goes where they said.

**6.12 Grants: give read-only memory or outcomes from another space; revoke** (wired)

- Control: static/js/apolloPane.js:1024-1061 (Let this space read ... in ...), :951 (Revoke)
- Route: routes/apollo_routes.py:472 (POST /spaces/{id}/grants), :479 (DELETE /grants/{id})
- Engine: src/apollo/spaces.py:287 (grant: one way, none across an airgap, none to a parent), :312 (revoke), :152-156 (scope reads live grants); used in src/apollo/frame.py:172-197 and knows._mine (read only, knows.py:86-89)
- Back to the board: static/js/apolloPane.js:1014-1073 (Reads from / Read by)
- Note: Works. A granted space's content reaches only Apollo's chat frame and the What Apollo knows page, never a lead's run; a memory grant reads stated Brain lines only, not the notebook.

**6.13 Grants: the uses log** (half-wired)

- Control: static/js/apolloPane.js:1074-1081 (Last reads)
- Route: routes/apollo_routes.py:466 (context)
- Engine: src/apollo/spaces.py:162 (log_use), called only from src/apollo/frame.py:187,194; read at spaces.py:392-398
- Back to the board: static/js/apolloPane.js:1078 (text only)
- Gap: Only a chat turn's frame logs a use. Reads of granted lines through the What Apollo knows page (apollo_routes.py:389) and the apollo tool's knows action (tool.py:138) are not logged. The log shows no time (the 'at' field is unused) and drops a grant's uses once it is revoked (spaces.py:376 reads live grants only).
- Fix the trace proposed: Call spaces.log_use in the /knows route and tool 'knows' when any returned line has via_grant; print x.at in apolloPane._drawSpace; include revoked grants' uses in spaces.context.
- Now: Open.

**6.14 The space of a chat session scopes the apollo tool and the frame Apollo is told** (wired)

- Control: a turn sent in the space's Apollo chat
- Route: routes/chat_routes.py:2760-2770 (frame), :3759 (into), :3812 (pinned tools); src/agent_tools/__init__.py:80
- Engine: src/apollo/frame.py:217-227 -> src/apollo/spaces.py:438 (space_of_session) -> frame.py:105-169; src/apollo/tool.py:148 -> :69-74 (refuses tasks/notes outside the scope), :85,:115,:125 (writes land in the space)
- Back to the board: the chat reply and tool result; new task on the deck static/js/apolloDeck.js:566
- Note: Works in a space's current chat. tool.py:148 throws away the 'is this an Apollo chat' flag, so the tool called from any other chat (or an earlier conversation of a space) acts on the top layer without saying so.

**6.15 The pane follows a space change; pane 'This space / All' toggle** (wired)

- Control: static/js/apolloPane.js:1358 (onSpaceChange), :354-368 (toggle)
- Route: routes/apollo_routes.py:182-188 (_view), :228, :366, :374, :549
- Engine: src/apollo/tasks.py:123-137 (_in_spaces; All leaves sealed spaces out); src/apollo/notebook.py:70-80; src/apollo/trust.py:127
- Back to the board: static/js/apolloPane.js:389 (space name on each row in All)
- Note: Works when the pane is open. The header status always reads the current layer (apolloPane.js:608), so at the top it does not count work inside spaces.

**6.16 The deck follows a space change; the deck's All spaces view** (half-wired)

- Control: static/js/apolloDeck.js:710 (onSpaceChange); bar label 'All spaces' static/js/apolloView.js:111
- Route: routes/apollo_routes.py:228, :366 with ?space=
- Engine: src/apollo/tasks.py:123
- Back to the board: static/js/apolloDeck.js:561-567 (rail, board, Needs you)
- Gap: Following a change works. There is no All view on the deck: spaceParam() returns 'top' or an id, never 'all' (static/js/apolloSpaces.js:77), yet the bar calls the top layer 'All spaces'. At 'All spaces' the rail, board and Needs you show only top-layer goals; a goal started in a space vanishes on switching back, and its Needs you is not on the deck. Nothing in the browser ever asks the server for the All view of /state.
- Fix the trace proposed: In apolloDeck.refresh send space=all when Sp.currentSpace() is null and tag each row with its space name (or rename the bar label to 'Apollo').
- Now: Open.

**6.17 Sealed spaces show only counts** (wired)

- Control: static/js/apolloPane.js:546-577 (Spaces section), :275-281 (locked Needs you row)
- Route: routes/apollo_routes.py:196-212 (state.children), :416-430 (spaces list with needs_you)
- Engine: src/apollo/spaces.py:323-341 (children: sealed child gives only a needs_you flag); src/apollo/rhythm.py:164-173
- Back to the board: static/js/apolloPaneModel.js:216-218 (childLine), :257-268 (lockedNeeds)
- Note: Works in the pane only; the deck shows nothing about child or sealed spaces. tasks.status's sealed_needs_you (src/apollo/tasks.py:265-269) is computed and never read by the browser.

**6.18 Moving a task between spaces** (half-wired)

- Control: none
- Route: routes/apollo_routes.py:279 (PATCH /tasks/{id} with space_id)
- Engine: src/apollo/tasks.py:201 -> :216-230 (move a top-level task and its sub-tasks)
- Back to the board: none
- Gap: A backend with no caller: no control in the deck or pane sends space_id (the only task PATCH in the UI is the budget, static/js/apolloPane.js:688), and the apollo tool's update_task drops space_id (src/apollo/tool.py:105-106). move() also has no check for a running lead or for crossing an airgap edge, and the task's notes and trust rows stay behind.
- Fix the trace proposed: Add a 'Move to' select to the pane's task view in apolloPane.js that PATCHes {space_id}; refuse in tasks.move while the task is working.
- Now: Open.

**6.19 The rules for deleting a space** (half-wired)

- Control: static/js/apolloPane.js:1083-1096 (Delete this space, press twice)
- Route: routes/apollo_routes.py:457
- Engine: src/apollo/spaces.py:266-284 (refused while it has sub-spaces, tasks, notes or lines; grants go with it)
- Back to the board: static/js/apolloPane.js:1092-1094 (toast, switch to parent)
- Gap: The rules run, but a used space can never be emptied from the product: any task blocks, done ones too, and any note, settled ones too (spaces.py:274-277 have no state filter), there is no delete route for tasks or notes, and moving has no control. The refusal says 'Finish or move them first', and finishing does not help. The space's chat and earlier chats are left orphaned and trust rows keep the dead space_id.
- Fix the trace proposed: In spaces.remove count only tasks not done and notes still open (or move finished ones to the parent), and add the move control above.
- Now: Open.

**6.20 The space context view in the pane** (wired)

- Control: static/js/apolloPane.js:551 (About this space) -> :1305 -> :961
- Route: routes/apollo_routes.py:466 (context), :440 (rename, airgap, local_only)
- Engine: src/apollo/spaces.py:365-400 (context), :207, :226, :257
- Back to the board: static/js/apolloPane.js:983-1097 (name, Edges, Reads from, Read by, Last reads, Delete)
- Note: Works. Reachable only from inside a space with the pane open (the link is not drawn at the top layer).

**6.21 New conversation inside a space** (wired)

- Control: static/js/apolloConversations.js:162 (New chat) -> :78 (sends the current space)
- Route: routes/apollo_routes.py:492
- Engine: src/apollo/conversations.py:55-103 (old chat filed as earlier, space.session_id cleared, chat_for makes the new one; briefings re-pointed)
- Back to the board: static/js/apolloConversations.js:90-91 (reload spaces, open the new chat)
- Note: Works. Caveat: the new chat is built from the top chat's model, not the space's last one (src/apollo/spaces.py:420-427), so in a local-only space with the top chat on a paid model the first turn is refused until the person picks a local model again; headers and approval mode are not carried either.

**6.22 Example spaces from Part 1 (Market Sniper, CyberKnox, Home)** (missing)

- Control: static/js/apolloPane.js:555 (hint text only)
- Route: none
- Engine: none (src/apollo/seed.py has no spaces; spaces.create is called only from routes/apollo_routes.py:437)
- Back to the board: none
- Gap: Nothing is seeded. A person starts with no spaces and makes each one by hand in the switcher. The names appear only in a docstring (src/apollo/spaces.py:5-6).
- Fix the trace proposed: If wanted, seed them once per account in src/apollo/seed.py; otherwise leave, since they are the owner's own examples.
- Now: Open: your call. Examples only; nothing to build unless asked.

**6.23 Apollo makes or switches a space when asked in chat or by voice (a tool call)** (missing)

- Control: none
- Route: none
- Engine: none: src/apollo/tool.py:37-38 ACTIONS has no space action
- Back to the board: none
- Gap: Part 1 says every structured action is a tool call; there is no tool action to make, open or move into a space, so 'make a space for CyberKnox' in chat can only be answered in words.
- Fix the trace proposed: Add make_space (name, inside, airgapped) to src/apollo/tool.py calling spaces.create, and return the space's chat id for the UI to open.
- Now: Open.

Notes from the trace of this area: Read only, in a frozen checkout of dev (cbdd32a); nothing run, nothing changed. Spaces are well built on the server for Apollo's own records (tasks, notes, lines, grants, frame, tool, All view) and the chat-bar switcher works. The breaks are at the edges where spaces meet the rest of Pantheon: (1) src/apollo/chat.py:107 post_line always writes to the top-layer chat, so a space's goal never reports in its own chat; this is the only row marked blocks_goal_run, and only for goals started inside a space; a person with no spaces is unaffected, so it is not the cause of the known 0-token symptom. (2) Generic Brain recall and auto memory extraction ignore spaces, which defeats memory scope and the airgap by default. (3) The pane-header switcher is hidden by cockpit.css:1328 whenever the pane is docked, which is the default. (4) The deck has no All view although the bar says 'All spaces'. (5) Move-task is backend only, so a used space cannot be deleted. Also seen, outside the listed features: trust is one row per owner+kind+tool (core/database.py:2281) with space_id overwritten by the latest task (src/apollo/trust.py:84), so 'just do it' earned in one space applies in every space, sealed ones included. A goal in a space runs on that space chat's model (src/apollo/runs.py:91), which is copied from the top chat when the space chat is first made. Not verified by running: that the switcher menu is not clipped by the chat top bar, and how sess.headers behave for a space chat on an API endpoint (chat_for does not copy headers).

## 7. Memory, voice, trust and rhythm

| # | Feature | At cbdd32a | Now | Blocks a goal | Checked |
|---|---|---|---|---|---|
| 7.1 | Memory lives in Pantheon (Brain for stated rules and facts, Apollo notebook for working state), survives a model swap | Wired | Wired |  | read |
| 7.2 | Stated rules and facts reach the lead and agents doing the work (not just Apollo's own chat) | Half-wired | Fixed |  | run |
| 7.3 | What Apollo knows about you page: stated or inferred, with evidence and date; edits at once; forget means delete | Half-wired | Open |  | read |
| 7.4 | Nobody mode never touches memory, notebook or the frame | Wired | Wired |  | read |
| 7.5 | Inferred lines stay marked until confirmed; hunches reach the model as questions, never as rules | Half-wired | Open |  | read |
| 7.6 | Trust per kind of work: the record and the 'just do it' offer after clean approvals (open question with the owner) | Half-wired | Partly |  | run |
| 7.7 | Just do it once granted, capped by the admin autonomy ceiling; take back | Wired | Wired |  | read |
| 7.8 | One voice with dials (terse or warm, playful or dry) set by the person | Wired | Wired |  | read |
| 7.9 | Dials adapt from reactions with one-tap undo (nudge_voice; open question with the owner) | Wired | Wired |  | run |
| 7.10 | Pushes back with evidence; no dial turns it off | Wired | Wired |  | read |
| 7.11 | Anti-flattery scenarios in each model's eval set hold pushback | Half-wired | Open |  | read |
| 7.12 | First light (the morning brief) speaks into Apollo chat | Half-wired | Open |  | read |
| 7.13 | Check-ins only when something changed; quiet hours hold | Half-wired | Fixed |  | run |
| 7.14 | Remembers small things: open loops and talked-through notes reach the frame (asks how Thursday went) | Half-wired | Open |  | read |
| 7.15 | The orb moves to point at things and highlight code in the chat (ui_control show) | Wired | Wired |  | read |
| 7.16 | The orb glows when it thinks | Half-wired | Open |  | read |
| 7.17 | The orb highlights code in an editor or diff view (show view <name>) | Half-wired | Open |  | read |
| 7.18 | One character: frame CHARACTER versus the personality seeded on the crew member | Half-wired | Open |  | read |

**7.1 Memory lives in Pantheon (Brain for stated rules and facts, Apollo notebook for working state), survives a model swap** (wired)

- Control: static/js/apolloPane.js:651 (What Apollo knows), static/js/apolloPane.js:580 (Open loops)
- Route: routes/apollo_routes.py:386 (GET/POST /api/apollo/knows), routes/apollo_routes.py:374 (GET /notebook), src/apollo/tool.py:113 (note) and :122 (remember)
- Engine: src/apollo/knows.py:51 and :131 (Brain file under DATA_DIR via MemoryManager, owner-filtered; sealed spaces in apollo-sealed/<id>/memory.json at :61); src/apollo/notebook.py:26 (ApolloNote table, core/database.py:2095); src/apollo/frame.py:82 rebuilt every turn, injected at routes/chat_routes.py:2766 and :3759
- Back to the board: static/js/apolloPane.js:872 (knows view), static/js/apolloPane.js:580 (loops)

**7.2 Stated rules and facts reach the lead and agents doing the work (not just Apollo's own chat)** (half-wired)

- Control: static/js/apolloPane.js:901 (Tell Apollo something to keep)
- Route: routes/apollo_routes.py:391
- Engine: src/apollo/runs.py:228 (apollo_brief) and :255 (apollo_plan_parts) build the lead's prompt with no call to knows; the only readers of knows.stated_rules are src/apollo/frame.py:125
- Back to the board: none
- Gap: The frame is added only in routes/chat_routes.py:2766 (Apollo's own chat). A goal's lead and its delegates run through the scheduler with apollo_brief plus runbook, and no Brain recall exists in src/task_scheduler.py or src/agent_loop.py, so a rule the person stated never reaches the agent that does the work.
- Fix the trace proposed: In src/apollo/runs.py apollo_plan_parts, append an own_context_message built from knows.stated_rules(owner, where=spaces.scope(db, owner, task.space_id, 'memory')) to context_messages.
- Now: Fixed. Stated rules and preferences ride into every lead's and teammate's run, scoped to the task's space.

**7.3 What Apollo knows about you page: stated or inferred, with evidence and date; edits at once; forget means delete** (half-wired)

- Control: static/js/apolloPane.js:651 (link), :813 (_lineRow: Edit, That is right, Forget), :901 (Add)
- Route: routes/apollo_routes.py:386 (list), :391 (add), :399 (confirm), :404 (edit), :409 (forget)
- Engine: src/apollo/knows.py:175 (what_apollo_knows), :196 (confirm), :210 (edit), :226 (forget removes the entry from the Brain file), read back into the model by src/apollo/frame.py:125 and :162 on the next turn
- Back to the board: static/js/apolloPane.js:872 (_drawKnows: What you told it / What it worked out)
- Gap: The date is computed (knows.py:115 `since`) and only used to sort (apolloPaneModel.js:99); _lineRow never draws it, and evidence is drawn only for inferred lines. Lines added on the page are saved as category 'fact' (pane sends only text, routes LineIn default), and frame.py:125 puts only rule/preference lines under 'follow these', so a page-typed rule reaches the model only through Brain's relevance recall.
- Fix the trace proposed: In static/js/apolloPane.js _lineRow, draw line.since as a date and evidence for every line that has it; in src/apollo/knows.py stated_rules, include stated lines of every category (or have the page send category 'rule').
- Now: Open.

**7.4 Nobody mode never touches memory, notebook or the frame** (wired)

- Control: static/js/chatStream.js:657 (incognito toggle)
- Route: routes/chat_routes.py:1921 (incognito flag)
- Engine: routes/chat_routes.py:2558 (denies manage_memory, apollo, fleet, search_chats), :2760 (no Apollo frame, so no pinned tools at :3812), src/apollo/tool.py:162 (apollo tool refuses under keeps_nothing), routes/chat_routes.py:3214 (no background extraction)
- Back to the board: none

**7.5 Inferred lines stay marked until confirmed; hunches reach the model as questions, never as rules** (half-wired)

- Control: static/js/apolloPane.js:852 (That is right)
- Route: routes/apollo_routes.py:399 (confirm); src/apollo/tool.py:122 (remember), :127 (confirm)
- Engine: src/apollo/knows.py:131 (inferred needs evidence, stored proposed), :237 (stated_rules leaves inferred out), :247 (open_hunches); src/apollo/frame.py:162-168 ('Hunches not yet confirmed (ask, don't act)'); src/memory_edges.py:259 keeps proposed lines out of general recall
- Back to the board: static/js/apolloPane.js:917 (What it worked out, with 'From: evidence')
- Gap: Marking is the model's choice with the unsafe default: tool.py:123 uses basis 'stated' when the model omits it, tool.py:127 lets the model itself confirm a hunch with no person in the loop, and manage_memory add (src/ai_interaction.py:343) writes committed lines that the page shows as stated. The seeded crew personality (src/task_scheduler.py:9772) tells briefings to store facts with manage_memory.
- Fix the trace proposed: In src/apollo/tool.py _do: drop the model's 'confirm' action (leave it to the route) and require basis explicitly for remember; in src/ai_interaction.py manage_memory add, pass status=STATUS_PROPOSED with provenance when the turn is an Apollo chat or an Apollo crew task.
- Now: Open.

**7.6 Trust per kind of work: the record and the 'just do it' offer after clean approvals (open question with the owner)** (half-wired)

- Control: static/js/apolloPane.js:215 and static/js/apolloDeck.js:397 (Allow once / Deny), static/js/apolloPane.js:236 (offer row: Just do it / Not now)
- Route: routes/task/task_routes.py:1154-1169 (answer route calls trust.record), routes/apollo_routes.py:549 (GET /trust), :557 (POST answer)
- Engine: src/apollo/trust.py:74 (record: 5 clean Allows in a row moves the row to 'offered'), :154 (answer needs may_use_auto), src/apollo/rhythm.py:185-192 (offer is news in the next check-in or briefing)
- Back to the board: static/js/apolloPane.js:627 (offers in the pane's Needs you only; the deck's Needs you never lists them)
- Gap: Built and live with no setting to turn it off, although the brief says not to build either way without asking. In practice it never fires from the board: trust.record returns None when the task has no kind (trust.py:81), and the go form sends no kind (static/js/apolloDeck.js:186); kind is set only if Apollo's chat model passes the optional create_task 'kind' (src/apollo/tool.py:82).
- Fix the trace proposed: Ask the owner first. To keep it: have src/apollo/tasks.py create (or goal_lead.write) set a kind for every goal; to hold it back: gate the offer step at src/apollo/trust.py:96 behind a setting that defaults off.
- Now: Partly. Kept, by the owner's decision of 2026-11-26, and it now has a switch: "Offer to just do it" in the pane, on by default. Off, no offer is made, an open offer is withdrawn and a kind already granted is asked about again; the grants come back when it is switched on. A goal started from the form still has no kind, so it cannot earn an offer.

**7.7 Just do it once granted, capped by the admin autonomy ceiling; take back** (wired)

- Control: static/js/apolloPane.js:247 (Just do it), :257 (Ask me again)
- Route: routes/apollo_routes.py:557 (yes needs may_use_auto, :566), :573 (DELETE take back)
- Engine: src/task_scheduler.py:5975 and :5986 (_apollo_just_does_it: trust.granted_kind plus may_use_auto asked at every card, then answer_question approve_task as 'Apollo'), src/apollo/trust.py:184
- Back to the board: src/task_scheduler.py:6003 (run log line 'You let Apollo just do ...'), static/js/apolloPane.js:253 (Apollo just does section)
- Note: Reachable only after an offer, so it inherits the missing-kind break above. A grant is keyed on kind plus the tool's name (tool_label, src/task_scheduler.py:5973), so a grant for a shell tool allows any command for that kind. Not built on the approval card's standing rules: it is its own table (ApolloTrust) answering each card Allow once.

**7.8 One voice with dials (terse or warm, playful or dry) set by the person** (wired)

- Control: static/js/apolloPane.js:1124 (_voiceSection: preset chips and two sliders)
- Route: routes/apollo_routes.py:537 (PUT /api/apollo/voice)
- Engine: src/apollo/voice.py:140 (set_voice), :271 (lines) read by src/apollo/frame.py:110 into the frame head, sent at routes/chat_routes.py:3759
- Back to the board: static/js/apolloPane.js:1128 (toast and redraw); the next Apollo chat reply
- Note: The dials shape Apollo's chat only. Briefings run on the crew member's seeded personality (src/task_scheduler.py:5843) with no voice lines, so First light ignores them. The check-in frequency dial lives in the Rhythm view and is off until the person picks an interval.

**7.9 Dials adapt from reactions with one-tap undo (nudge_voice; open question with the owner)** (wired)

- Control: none (the model calls it; src/apollo/frame.py:35-37 tells it to on every Apollo turn)
- Route: src/tool_schemas.py:370 (apollo action nudge_voice) -> src/apollo/tool.py:130
- Engine: src/apollo/voice.py:182 (nudge: one step, with a reason; refused if the person set that dial this week, undid that direction this month, or it was nudged today)
- Back to the board: static/js/apolloPane.js:1160-1173 (nudge line with Undo -> routes/apollo_routes.py:543 -> voice.py:226)
- Note: Built and on by default with no setting to turn it off, although the brief says not to build either way without asking. It happens only when the model chooses to call the tool; nothing server-side reads reactions.
- Now: Kept, by the owner's decision of 2026-11-26, and it now has a switch: "Let Apollo adjust its voice" in the pane's Voice section, on by default. Off, a nudge is refused and Apollo is no longer told it may adjust; the person's own dial changes still work.

**7.10 Pushes back with evidence; no dial turns it off** (wired)

- Control: static/js/apolloPane.js:1175 (the pane says no setting turns it off; there is no control for it)
- Route: none
- Engine: src/apollo/frame.py:23 (CHARACTER) and src/apollo/voice.py:63 and :267 (PUSHBACK appended to the voice lines at every dial setting; frame.py:113 adds it even if voice fails)
- Back to the board: the Apollo chat reply

**7.11 Anti-flattery scenarios in each model's eval set hold pushback** (half-wired)

- Control: none (command line only: python -m src.apollo.pushback, src/apollo/pushback.py:204)
- Route: routes/apollo_routes.py:524 (GET /voice reads the badge at :533)
- Engine: src/apollo/pushback.py:41 (4 cases), :145 (run), :170 (writes a row to agent_proofs.jsonl), :196 (fit_for)
- Back to the board: static/js/apolloPane.js:1176 and static/js/apolloPaneModel.js:343 (heldLine)
- Gap: Nothing in the server ever runs it: no route, no schedule, no hook on a model change, and src/agents/evals.py has no anti-flattery case. Until an operator runs the command the pane says 'Pushback hasn't been measured on <model> yet', and a failing badge gates nothing.
- Fix the trace proposed: Add POST /api/apollo/voice/measure in routes/apollo_routes.py that runs pushback.run(endpoint_call(url, model), runs=5) for pushback.talk_model in the background and writes the row, with a 'Measure' button beside heldLine.
- Now: Open.

**7.12 First light (the morning brief) speaks into Apollo chat** (half-wired)

- Control: static/js/apolloPane.js:1102 (When Apollo speaks) -> :1231 (Add First light)
- Route: routes/apollo_routes.py:514 (PUT /api/apollo/rhythm)
- Engine: src/apollo/rhythm.py:294 (save: a daily ScheduledTask on the Apollo crew member and chat), src/task_scheduler.py:6051-6055 (kind_of), :6139 and :5645 (_apollo_briefing: digest section into _execute_checkin, model call at :5841)
- Back to the board: src/task_scheduler.py:4360 -> :6391 (_deliver_task_result writes into the Apollo chat session); src/apollo/conversations.py:98 moves it to a new conversation
- Gap: None exists by default: ensure_assistant_defaults seeds no briefing (src/task_scheduler.py:9832), so Apollo is silent until the person adds one. When it runs, its system prompt is the crew personality (task_scheduler.py:5843), not frame.CHARACTER or the voice dials, and the briefing prompt is posted into the chat as a user message (task_scheduler.py:6480).
- Fix the trace proposed: In src/task_scheduler.py ensure_assistant_defaults (after the crew commit), call rhythm.save(db, owner, briefings=[{'time': '07:00', 'enabled': True}]) if the owner wants a default; in _apollo_briefing use the frame character and voice lines as the system prompt.
- Now: Open.

**7.13 Check-ins only when something changed; quiet hours hold** (half-wired)

- Control: static/js/apolloPane.js:1243 (interval select), :1260 (quiet hours form)
- Route: routes/apollo_routes.py:514 (PUT /api/apollo/rhythm)
- Engine: src/apollo/rhythm.py:310-328 (cron task), src/task_scheduler.py:6058 -> :5631 (_apollo_checkin, no model) -> src/apollo/rhythm.py:234 (quiet hours at :238, news at :241)
- Back to the board: src/apollo/chat.py:107 (post_line into the Apollo chat with the news)
- Gap: A quiet check-in is not quiet. _apollo_checkin returns its run line as the task result, the run ends success, and src/task_scheduler.py:4360 delivers it through _deliver_task_result (output_target defaults to 'session'), which writes a user message 'Apollo's check-in.' plus the line ('Nothing changed since Apollo last spoke, so it stayed quiet.', 'Quiet hours: Apollo stayed quiet.', or 'Spoke: N new.') into the Apollo chat on every tick (task_scheduler.py:6480-6493). The test calls _execute_llm_task directly, so it misses this. Check-ins are also off until the person picks an interval.
- Fix the trace proposed: In src/apollo/rhythm.py save, create the check-in task with output_target='silent' (the _task call at :323); _deliver_task_result returns for any target other than session or notification.
- Now: Fixed. A check-in's run line stays in the run log; only news reaches the chat.

**7.14 Remembers small things: open loops and talked-through notes reach the frame (asks how Thursday went)** (half-wired)

- Control: none for adding (the model calls it); static/js/apolloPane.js:580 (Open loops: Settled / Drop)
- Route: src/apollo/tool.py:113 (action note), :117 (settle_note); routes/apollo_routes.py:381 (PATCH /notebook/{id})
- Engine: src/apollo/notebook.py:26 (add); src/apollo/frame.py:142-148 (open loops and 'Already talked through (not news)' in the frame tail every turn); src/apollo/rhythm.py:194 (loops in the briefing section)
- Back to the board: static/js/apolloPane.js:644 (Open loops section); the Apollo chat reply
- Gap: The read side is wired. The only writer is the model choosing to call apollo action note (the single caller of notebook.add is tool.py:114): no server rule records a promise or a settled topic, and there is no route or control for the person to add one. Notes carry no date, so nothing brings a loop back on its day; 'how Thursday went' exists only as a voice line at warmth 2 (src/apollo/voice.py:53).
- Fix the trace proposed: Add POST /api/apollo/notebook in routes/apollo_routes.py with an add box in _loopsSection, and a due date on ApolloNote that src/apollo/rhythm.py digest treats as news when it arrives.
- Now: Open.

**7.15 The orb moves to point at things and highlight code in the chat (ui_control show)** (wired)

- Control: model tool call: src/tool_schemas.py:892 (ui_control, action show at :897), pinned in every Apollo turn by src/apollo/frame.py:53 and routes/chat_routes.py:3812
- Route: src/tool_schemas.py:2690 (show_content) -> src/ai_interaction.py:695
- Engine: src/apollo/orb.py:57 (show returns ui_event orb_show), emitted at src/agent_loop.py:12624
- Back to the board: static/js/chatStream.js:785 -> static/js/apolloOrb.js:592 -> :509 (show: pane, needs_you, activity, task, chat_input, code with lines via highlightCode :450)

**7.16 The orb glows when it thinks** (half-wired)

- Control: static/js/assistant.js:482 (orb mounts when the Apollo chat is open)
- Route: none
- Engine: static/js/chat.js:625 (pantheon:chat-busy-change) -> static/js/apolloOrb.js:582 (thinking)
- Back to the board: static/js/apolloOrb.js:279 (_paint), static/js/apolloOrbModel.js:22 (mood)
- Gap: Thinking follows only the foreground chat stream. A goal started with go on the board (POST /api/apollo/tasks, no chat turn) or a lead running in the background never makes it glow: the only task signal the orb reads is needs_you (apolloOrb.js:554-567 and :591).
- Fix the trace proposed: In static/js/apolloOrb.js _look and the pantheon:apollo-state handler, set a working signal from status.state === 'working' and add a 'working' mood to static/js/apolloOrbModel.js.
- Now: Open.

**7.17 The orb highlights code in an editor or diff view (show view <name>)** (half-wired)

- Control: model tool call: src/apollo/orb.py:29 (place 'view')
- Route: src/ai_interaction.py:695
- Engine: src/apollo/orb.py:57
- Back to the board: static/js/apolloOrb.js:534-544 (looks the name up in _views)
- Gap: Nothing registers a code view: registerCodeView (static/js/apolloOrb.js:464) has no caller in static/js, so show view always returns false and nothing moves. Only code blocks in the chat can be marked.
- Fix the trace proposed: Call window.pantheonOrb.registerCodeView from the document editor and diff modules with element, rangeRects and reveal.
- Now: Open.

**7.18 One character: frame CHARACTER versus the personality seeded on the crew member** (half-wired)

- Control: static/js/assistant.js:189 (Personality textarea in Apollo settings) and static/js/apolloPane.js:1124 (Voice dials)
- Route: routes/assistant_routes.py:191 (saves crew.personality); routes/apollo_routes.py:537 (saves dials)
- Engine: Chat turns: src/apollo/frame.py:19 CHARACTER plus voice lines via routes/chat_routes.py:2766 (crew.personality is never read in a chat turn). Briefings and any scheduled task on the Apollo crew member: crew.personality as the system prompt at src/task_scheduler.py:5843 and :6153, seeded at :9736
- Back to the board: the Apollo chat reply; the briefing message
- Gap: There are two prompts, used on different paths, and they disagree. The seeded personality is fixed 'warm, a little dry' with no pushback line, tells the model to store facts with manage_memory (unmarked, committed) and to ask the user in words ('NEVER send emails without explicit instruction', 'ask rather than guess'); CHARACTER says use apollo remember with basis, and 'make the call; never ask permission in words'. Editing Personality in settings changes briefings only and never the chat; accounts migrated by seed.become_apollo keep their old Assistant personality.
- Fix the trace proposed: Make frame.character plus voice.lines the system prompt for Apollo's briefings in src/task_scheduler.py _apollo_briefing, and cut default_personality in ensure_assistant_defaults down to what CHARACTER does not cover (or append the person's Personality text to the frame head so one control feeds both paths).
- Now: Open.

Notes from the trace of this area: Nothing in this area stops the goal loop (state goal -> lead -> tokens -> plan -> delegate -> workstation); every blocks_goal_run is false. Read-only audit of a frozen checkout of dev at cbdd32a; nothing was run, so every finding is from reading the code. Three things worth acting on first: 1. Check-in bug: once the person turns check-ins on, every tick writes 'Apollo's check-in.' plus its run line into the Apollo chat, including during quiet hours (src/task_scheduler.py:4360 -> :6391). One-line fix in src/apollo/rhythm.py:323. 2. Both open questions are already built and live with no off switch: nudge_voice (frame.py:35 instructs it every turn) and the just-do-it offer (trust.py:96). The offer is only dormant by accident, because goals started from the board have no kind (apolloDeck.js:186, trust.py:81). 3. Two Apollo prompts: chat uses frame.CHARACTER plus dials; First light uses the seeded crew personality, which ignores the dials, has no pushback line and tells the model to write memory through manage_memory. Defaults on a fresh account: no briefing, no check-in, no quiet hours, dials at 0, pushback unmeasured. Apollo never speaks unasked until the person sets it up in the pane. Memory writes that are not page edits (notes, inferred lines, nudges) all depend on the model choosing to call the apollo tool; there is no server-side writer. A goal's lead never receives the person's stated rules. Outside this area but seen: a line kept in a non-airgapped space sits in the main Brain file tagged apollo_space, and Brain's general recall (src/memory_retrieval.py) does not read that tag, so it can surface in ordinary chats and other spaces. knows.remember/edit/forget also skip the vector index sync that routes/memory/memory_routes.py does (keyword recall still works; forget is still effective because recall ranks over the store).

## 8. Model-agnostic: server rules, tool calls, caps

| # | Feature | At cbdd32a | Now | Blocks a goal | Checked |
|---|---|---|---|---|---|
| 8.1 | Server rules: task state, what gets surfaced, approval gates, space boundaries | Wired | Wired |  | read |
| 8.2 | Server rule that a goal said in Apollo's chat or by voice becomes a task | Half-wired | Partly | yes | read |
| 8.3 | Server rule for memory writes: stated vs inferred until the person confirms | Half-wired | Open |  | read |
| 8.4 | Structured actions as tool calls with a schema: `apollo` and `fleet` | Wired | Wired |  | read |
| 8.5 | Things Apollo still parses out of prose (done/outcome, report heading, reviewer verdict, carry-forward) | Half-wired | Partly | yes | run |
| 8.6 | 'Post card' as a tool action | Missing | Open |  | read |
| 8.7 | Two roles: a fast talk model and a doing model each task or agent picks | Missing | Open |  | read |
| 8.8 | Small-model path: what an Apollo chat turn sends (core tools plus find_tools) | Wired | Wired |  | read |
| 8.9 | Small-model path: what a lead run sends (closed allowed_tools list) | Half-wired | Fixed | yes | run |
| 8.10 | Graceful floor: a tool-less model still chats, Apollo chat | Wired | Wired |  | read |
| 8.11 | Graceful floor: a tool-less model in a lead run | Half-wired | Partly |  | run |
| 8.12 | Scripted scenario suite per model: anti-flattery (pushback) | Half-wired | Open |  | read |
| 8.13 | Scripted scenario suite per model for Apollo goals (go, plan, delegate, workstation) | Missing | Partly |  | run |
| 8.14 | Approval card only for speaks-for-you, spends, deletes, irreversible; everything else just happens (lead run defaults) | Half-wired | Fixed |  | run |
| 8.15 | Shell on the person's own workstation in a lead run; what Auto and Computer Use full mode change | Half-wired | Fixed |  | run |
| 8.16 | How an unattended lead run's ask is surfaced | Wired | Wired |  | run |
| 8.17 | Goal state after a lead's run ends without a report (card denied or lapsed, time limit, skipped) | Half-wired | Fixed | yes | run |
| 8.18 | Admin cap: apollo_goal_token_cap | Half-wired | Open |  | read |
| 8.19 | Admin cap: agents_max_concurrent | Half-wired | Partly |  | read |
| 8.20 | Admin cap: agents_paused | Half-wired | Fixed |  | run |
| 8.21 | Admin cap: the autonomy ceiling (can_auto_approve) | Wired | Wired |  | read |
| 8.22 | Trust widening per kind for goals started from the deck | Half-wired | Partly |  | run |
| 8.23 | Lead run limit: max_steps | Half-wired | Partly |  | read |
| 8.24 | Lead run limit: max_minutes | Half-wired | Fixed | yes | run |
| 8.25 | Lead run limit: runs_per_day | Half-wired | Partly |  | read |
| 8.26 | What a lead is told: apollo_brief, context messages, kickoff prompt | Half-wired | Partly |  | run |
| 8.27 | update_plan inside a scheduled lead run, and where its output goes | Half-wired | Fixed | yes | run |

**8.1 Server rules: task state, what gets surfaced, approval gates, space boundaries** (wired)

- Control: static/js/apolloDeck.js:563 (deck poll and redraw)
- Route: routes/apollo_routes.py:228 (GET /api/apollo/tasks), :366 (GET /approvals)
- Engine: src/apollo/tasks.py:155 set_state; src/apollo/runs.py:309 report_landed called at src/task_scheduler.py:6350; gate src/tool_capabilities.py:2968; space scope src/apollo/tool.py:69-74, src/apollo/runs.py:177-184; check-in with no model src/task_scheduler.py:6058
- Back to the board: static/js/apolloDeck.js:470 (_drawGoal); src/apollo/chat.py:107 post_line

**8.2 Server rule that a goal said in Apollo's chat or by voice becomes a task** (half-wired)

- Control: static/js/apolloView.js:128 (forces Agent mode; composer is the generic chat)
- Route: routes/chat_routes.py:3812 (pins frame.TOOLS)
- Engine: src/apollo/frame.py:25-27 (prompt line only); src/apollo/tool.py:80-96 (create_task, runs only if the model calls it)
- Back to the board: static/js/apolloDeck.js:563
- Gap: Nothing server-side turns a stated goal into a task: it happens only if the model calls apollo create_task (frame.py:25 is prompt text). Only the deck form (apolloDeck.js:184 -> apollo_routes.py:242) is deterministic.
- Fix the trace proposed: In routes/chat_routes.py, for an Apollo chat turn, force tool_choice/first call to `apollo` when the message classifies as a goal, or route the composer's goal intent to POST /api/apollo/tasks.
- Now: Partly. See row 1.1.

**8.3 Server rule for memory writes: stated vs inferred until the person confirms** (half-wired)

- Control: static/js/apolloPane.js (What Apollo knows page)
- Route: routes/apollo_routes.py:391-402 (person's own writes and confirm)
- Engine: src/apollo/tool.py:122-129; src/apollo/knows.py:131-167, :196
- Back to the board: routes/apollo_routes.py:386 (GET /knows)
- Gap: On the tool path the basis is whatever the model passes (default 'stated', tool.py:123) and the model itself can call action confirm (tool.py:127) with no card, so 'inferred until you confirm' is held only by the prompt.
- Fix the trace proposed: In src/apollo/tool.py _do: default basis to 'inferred', and drop `confirm` from the tool (leave it to POST /api/apollo/knows/{id}/confirm) or make it raise an approval.
- Now: Open.

**8.4 Structured actions as tool calls with a schema: `apollo` and `fleet`** (wired)

- Control: none (model tool call)
- Route: src/tool_schemas.py:365 (apollo), :398 (fleet); fenced tags src/tool_parsing.py:806-807
- Engine: src/agent_tools/__init__.py:80-81 -> src/apollo/tool.py:159, src/apollo/fleet_tool.py:121
- Back to the board: src/apollo/tool.py:95 (tool result); board via routes/apollo_routes.py:332 (team)

**8.5 Things Apollo still parses out of prose (done/outcome, report heading, reviewer verdict, carry-forward)** (half-wired)

- Control: none
- Route: none
- Engine: src/apollo/runs.py:347-360, :386-390 (## Report + first line = outcome, any text = Done); src/apollo/fleet.py:282-287 (Verdict: regex), :432 (person's 'pass' words); src/agents/runtime.py:369-384, :499-508; src/apollo/runs.py:264 (next_step prefix)
- Back to the board: static/js/apolloDeck.js:504 (Outcome)
- Gap: A lead's run ending with any non-empty text marks the goal Done with its first line as the outcome (delivers is a bare 'answer', goal_lead.py:178); no finish/report tool call exists. A review passes only if the reviewer's prose matches /verdict: pass/.
- Fix the trace proposed: Add fleet actions `report {outcome, made[]}` and `verdict {pass\|changes, why}` (src/tool_schemas.py + src/apollo/fleet_tool.py _do) and have runs.report_landed set needs_you ('ended without a report') when neither was called.
- Now: Partly. A goal is not Done on its lead's word alone while its plan has open steps, when the lead only talked, or when its model gave nothing. The outcome line and a review verdict are still read from prose.

**8.6 'Post card' as a tool action** (missing)

- Control: none
- Route: none
- Engine: none (src/apollo/chat.py:107 post_line is server-only)
- Back to the board: none
- Gap: The apollo and fleet schemas have no action that posts a card or a result line with outputs; lines come only from report_landed/report_failed.
- Fix the trace proposed: Add action `post` {task_id, line, outputs[]} to src/apollo/tool.py calling chat.post_line with typed metadata.
- Now: Open.

**8.7 Two roles: a fast talk model and a doing model each task or agent picks** (missing)

- Control: none (only the chat's model picker stays, static/js/apolloView.js:18; new-goal form static/js/apolloDeck.js:184-187 has no model)
- Route: routes/apollo_routes.py:33-41 (TaskIn has no model field)
- Engine: src/apollo/runs.py:76-108, :168-170, :222 (every lead and delegate is put on Apollo's chat model)
- Back to the board: none
- Gap: There is one model: runs._run_on forces each written lead and each delegate onto the Apollo chat session's endpoint/model; no field on ApolloTask, the apollo/fleet schemas or the UI picks a doing model, and manifest needs.model only warns (task_scheduler.py:6103).
- Fix the trace proposed: Add endpoint_url/model to ApolloTask, TaskIn, apollo create_task and fleet `lead`; in runs._run_on prefer the task's own before apollos_model().
- Now: Open.

**8.8 Small-model path: what an Apollo chat turn sends (core tools plus find_tools)** (wired)

- Control: static/js/apolloView.js:128
- Route: routes/chat_routes.py:2761-2770 (frame), :3759, :3812
- Engine: src/agent_loop.py:1337-1472 (plan_turn_tool_suite, pins at :1455), :9041; src/tool_index.py:1042 (find_tools on a partial turn); src/context_budget.py:1021-1025 with local_tool_budget_tokens 8000 (src/settings.py:866)
- Back to the board: chat stream

**8.9 Small-model path: what a lead run sends (closed allowed_tools list)** (half-wired)

- Control: static/js/apolloDeck.js:184 (Start it)
- Route: routes/apollo_routes.py:242-262
- Engine: src/apollo/goal_lead.py:47 (DEFAULT_TOOLS), src/agents/runtime.py:354-356 (+fleet), src/task_scheduler.py:6069, :6224, :6640-6658; suite plan skipped src/agent_loop.py:8725
- Back to the board: static/js/apolloDeck.js:470
- Gap: A goal started from the deck gets web_search, web_fetch, read_file, ls, update_plan, fleet (about 1.8k tokens of schema): no shell, no computer, no find_tools, so it cannot touch the workstation. Every delegate is cut to its parent's kit (fleet.py:124-136, :202), so it cannot hand shell work on either.
- Fix the trace proposed: In src/apollo/goal_lead.py make DEFAULT_TOOLS include bash, write_file, edit_file (and computer when the route has vision), and have routes/apollo_routes.py create_task pass a server-chosen kit.
- Now: Fixed. The closed list now holds the working kit.

**8.10 Graceful floor: a tool-less model still chats, Apollo chat** (wired)

- Control: static/js/apolloView.js:128
- Route: routes/chat_routes.py:3755
- Engine: src/agent_loop.py:2110-2163 (tool_schema_offer -> fenced), :1857 (apollo fenced section), :6104 (fenced parser); src/tool_parsing.py:806
- Back to the board: chat stream

**8.11 Graceful floor: a tool-less model in a lead run** (half-wired)

- Control: static/js/apolloDeck.js:184
- Route: routes/apollo_routes.py:242
- Engine: src/task_scheduler.py:6253-6273 (plain call with no tools when the loop fails), :6875-6899; fenced fleet section src/agent_loop.py:1858
- Back to the board: src/apollo/runs.py:358-360
- Gap: The floor works as a chat, but its text is taken as the lead's report, so a model that only talked marks the goal Done. The fenced fleet line omits propose_agent.
- Fix the trace proposed: In src/apollo/runs.report_landed, a run with no tool step (run_steps empty) goes to needs_you ('the model did no work on this') instead of Done.
- Now: Partly. A lead that only talked comes back to the person with what it said, and taking it is one press. The fenced fleet line still omits propose_agent.

**8.12 Scripted scenario suite per model: anti-flattery (pushback)** (half-wired)

- Control: static/js/apolloPane.js:1176 (shows the badge only)
- Route: routes/apollo_routes.py:533 (reads fit_for)
- Engine: src/apollo/pushback.py:204-217 (CLI main only)
- Back to the board: static/js/apolloPane.js:1176
- Gap: The suite runs only from `python -m src.apollo.pushback`; no route, control or schedule runs it for the person's talk model, so the badge is unmeasured on a normal install.
- Fix the trace proposed: Add POST /api/apollo/voice/measure in routes/apollo_routes.py calling pushback.run on pushback.talk_model, and a Measure button beside heldLine.
- Now: Open.

**8.13 Scripted scenario suite per model for Apollo goals (go, plan, delegate, workstation)** (missing)

- Control: none
- Route: none
- Engine: none (src/agents/evals.py covers saved agents; a written goal lead has no evals)
- Back to the board: none
- Gap: No scenario suite exists that presses go on a goal against a model and checks tokens, a plan, a hand-off and a workstation step.
- Fix the trace proposed: Add src/apollo/goal_eval.py modelled on pushback.py: scripted goals through tasks.create + runs.prepare + run_task_now, asserting a fleet delegate and a bash step, writing an agent_proofs row.
- Now: Partly. 45 goals run in CI on a scripted model (`tests/test_apollos_goal_suite_*.py`), and `scripts/apollo_goal_suite.py` drives real goals against whatever model a running Pantheon is on. It has not yet been run on a real local model: there is none in the sandbox this was built in.

**8.14 Approval card only for speaks-for-you, spends, deletes, irreversible; everything else just happens (lead run defaults)** (half-wired)

- Control: static/js/apolloDeck.js:422 (approval rows)
- Route: routes/apollo_routes.py:366
- Engine: src/apollo/goal_lead.py:48-49, :113-119; src/tool_capabilities.py:2968-3003 (hire ask), :130-135 (web_fetch carries network_egress), :276-277 (fleet is write_private), :1930-1942
- Back to the board: static/js/apolloDeck.js:397
- Gap: Reads ask: every web_fetch in the default kit asks (network_egress is not in ALLOWED_EFFECTS). After any web_search result or a teammate's report (fleet.py:466 arms the gate) each fleet delegate, ask and escalate also raises a card.
- Fix the trace proposed: In goal_lead.ALLOWED_EFFECTS allow network_egress for web_fetch only, and register fleet's actions in src/tool_capabilities.py as user_interaction so the post-external gate does not stop hand-offs.
- Now: Fixed. Hand-offs never ask. Web fetches and shell work are allowed inside the person's workstation and ask elsewhere; deletes and overwrites always ask.

**8.15 Shell on the person's own workstation in a lead run; what Auto and Computer Use full mode change** (half-wired)

- Control: none in Apollo (Auto is per chat; Computer Use acceptance is outside Apollo)
- Route: none
- Engine: src/tool_capabilities.py:2672-2695 (hire table answers before the workstation lift and before Auto), :2806; src/agent_loop.py:7833-7836, :7865
- Back to the board: static/js/apolloDeck.js:422
- Gap: execute_code is 'ask' in every written lead, so each shell command parks the run on a card. Computer Use 'full mode' and Auto change nothing, because _hire_decision_for returns first; only a per-kind 'just do it' grant answers the card (task_scheduler.py:5986).
- Fix the trace proposed: In ToolRunSecurityContext.decision_for let _workstation_decision_for answer before a hire's `ask` (not `never`) for goal leads, or have goal_lead._effects mark execute_code/write_workspace allow when workstation_lift_for(owner) is true.
- Now: Fixed. The lead's table hands shell work to the trust ladder and Computer Use, as the person's own chat does.

**8.16 How an unattended lead run's ask is surfaced** (wired)

- Control: static/js/apolloDeck.js:422, static/js/apolloPane.js:283
- Route: routes/apollo_routes.py:366-372; answer at routes/task/task_routes.py:1155
- Engine: src/task_scheduler.py:6804-6821 (TaskWaiting), :4395-4416 (run parks), :5935-5984 (notification); src/apollo/chat.py:126-158
- Back to the board: static/js/apolloDeck.js:397

**8.17 Goal state after a lead's run ends without a report (card denied or lapsed, time limit, skipped)** (half-wired)

- Control: static/js/apolloDeck.js:397 (Deny)
- Route: routes/task/task_routes.py:1155
- Engine: src/task_scheduler.py:5884-5897 (deny/lapse returns 'error'), :4361-4394 (timeout), :4582-4620 (skipped); report_failed is called only at :4844-4850
- Back to the board: none
- Gap: report_failed runs only in the generic `except Exception` path. A denied card, a card that lapses after 12h (workflow_runs.py:109), a timeout and a skipped run all end the run without touching the ApolloTask, so the goal reads Working with nothing behind it.
- Fix the trace proposed: In src/task_scheduler.py _execute_task_locked, call _apollo_runs.report_failed(db, task.id, run.error or run.result, post=self._post_to_apollo) after the main try whenever run.status is error or skipped for a hire's task.
- Now: Fixed. Every such ending leaves the goal asking with the reason.

**8.18 Admin cap: apollo_goal_token_cap** (half-wired)

- Control: none
- Route: routes/auth_routes.py:1535 (generic POST /api/auth/settings); read at routes/apollo_routes.py:204
- Engine: src/apollo/budget.py:25-39, :83-93 called at src/apollo/runs.py:185-196; charge at src/apollo/runs.py:332-336
- Back to the board: static/js/apolloPaneModel.js:65-73 (budgetLine)
- Gap: No Settings control sets it (no reference in static/ or admin_tools.py). It is checked only before a run starts and charged only when a run lands, so one run can overshoot and failed, timed-out or denied runs are never charged.
- Fix the trace proposed: Add a number input in static/index.html Settings > Agents saved by static/js/agentsSettings.js; charge in runs.report_failed too.
- Now: Open.

**8.19 Admin cap: agents_max_concurrent** (half-wired)

- Control: static/index.html:4227; static/js/agentsSettings.js:117
- Route: routes/auth_routes.py:1535
- Engine: src/agents/runtime.py:257-262, :289-292 (TaskDeferred); src/task_scheduler.py:4417-4438
- Back to the board: none
- Gap: Default is 2, so a lead plus a second delegate is deferred 120s; the deferred run comes back through the due loop as background work that waits for the person to go idle (task_scheduler.py:3357, :4237). The reason lands on ScheduledTask.defer_reason, never on the goal, which reads Working.
- Fix the trace proposed: In the TaskDeferred branch set the ApolloTask next_step to the defer sentence and re-queue with started_by=person via _start_apollo_after instead of next_run.
- Now: Partly. Says why and starts when there is room. The default is still 2.

**8.20 Admin cap: agents_paused** (half-wired)

- Control: static/index.html:4219; static/js/agentsSettings.js:109
- Route: routes/auth_routes.py:1563
- Engine: src/agents/runtime.py:251-254, :287-288 (AgentRunRefused -> skipped at src/task_scheduler.py:4582)
- Back to the board: none
- Gap: Enforced, but start_run already answered True (run_task_now spawns and returns, task_scheduler.py:9275) and the skipped run never reaches report_failed, so pressing go while paused shows Working with no word why.
- Fix the trace proposed: In src/apollo/runs.prepare, check runtime.agents_paused() first and return (None, ALL_PAUSED) with the task set to needs_you.
- Now: Fixed. A goal started while agents are paused asks, with the admin's reason.

**8.21 Admin cap: the autonomy ceiling (can_auto_approve)** (wired)

- Control: static/js/admin.js:81 (Settings > Users privilege); static/js/apolloPane.js:242 (offer yes/no)
- Route: routes/apollo_routes.py:557-571
- Engine: src/approval_mode.py:374-402; src/apollo/trust.py:154-170; per card src/task_scheduler.py:5995-5996
- Back to the board: static/js/apolloPane.js:647 (just-does section)

**8.22 Trust widening per kind for goals started from the deck** (half-wired)

- Control: static/js/apolloDeck.js:184-187
- Route: routes/task/task_routes.py:1162-1176
- Engine: src/apollo/trust.py:74-82
- Back to the board: static/js/apolloPane.js:629
- Gap: trust.record returns None when the task has no kind, and the deck's new-goal form sends none, so approvals on deck-started goals never build a record or an offer.
- Fix the trace proposed: In src/apollo/tasks.create default kind from goal_lead.role_name(title, brief) when none is given.
- Now: Partly. The owner kept the offer (2026-11-26) and it has its switch. Still open: the New goal form sends no kind, so approvals on those goals build no record.

**8.23 Lead run limit: max_steps** (half-wired)

- Control: none
- Route: none
- Engine: src/apollo/goal_lead.py:179; src/agents/hires.py:527; src/task_scheduler.py:6678, :6707; lifted at src/agent_loop.py:7497-7505 (LOCAL_ROUND_LIFT 100000, :7494; src/runtime_limits.py:91-93)
- Back to the board: none
- Gap: On a local model the 30-step cap is lifted to 100,000 unless an admin pinned agent_max_rounds. Where it does hold, the loop's rounds_exhausted event (agent_loop.py:13222) is ignored by the scheduler and the goal is marked Done from whatever text exists.
- Fix the trace proposed: Pass a hire's max_steps as pinned (no local lift) in TaskScheduler._run_agent_loop, and on rounds_exhausted have runs.report_landed set needs_you ('ran out of steps').
- Now: Partly. Running out of steps with the plan open now asks instead of Done. The local-model lift of the step cap is unchanged.

**8.24 Lead run limit: max_minutes** (half-wired)

- Control: none
- Route: none
- Engine: src/apollo/goal_lead.py:179; src/agents/hires.py:528; src/task_scheduler.py:4283-4288, :4361-4394
- Back to the board: none (a generic task error notification only, src/task_scheduler.py:4699)
- Gap: After 20 minutes the run is ended 'error' inside the TimeoutError branch, which never calls report_failed, so the goal stays Working forever. On a local model this is the only limit that bites (max_steps is lifted).
- Fix the trace proposed: Call _apollo_runs.report_failed(db, task.id, msg, post=self._post_to_apollo) in the asyncio.TimeoutError branch of _execute_task_locked.
- Now: Fixed. A timed-out run leaves the goal asking.

**8.25 Lead run limit: runs_per_day** (half-wired)

- Control: none
- Route: none
- Engine: src/agents/runtime.py:240-248, :308-315 (AgentRunRefused, hire parked)
- Back to the board: none
- Gap: At 24 runs in 24h the hire is parked and the run is recorded skipped; the goal is not told and stays Working, and the sentence points to the Agents window where a goal lead is not listed.
- Fix the trace proposed: Same hook as above: report_failed on a skipped hire run, with the refusal sentence as the question.
- Now: Partly. The goal is told, and Run again un-parks the lead. The limit's sentence still points at Agents, where a written lead is not listed.

**8.26 What a lead is told: apollo_brief, context messages, kickoff prompt** (half-wired)

- Control: static/js/apolloDeck.js:184
- Route: routes/apollo_routes.py:254 (runs.prepare)
- Engine: src/apollo/runs.py:228-252 (brief), :255-273, :33 and :221 (kickoff); src/apollo/fleet.py:445-452, :455-478; src/apollo/goal_lead.py:52-59; src/agents/runtime.py:346-364; src/task_scheduler.py:6157-6158, :6603-6617
- Back to the board: lead's task chat (src/apollo/chat.py:68)
- Gap: The chain connects, but the lead is told 'use only the tools you are given' and 'hand it to a teammate' while a teammate can hold no more than the lead's reading kit; it is never told a workstation or phone exists, which tool names a teammate may be given, or to write a plan.
- Fix the trace proposed: In runs.apollo_brief add the kit by name, what a delegate may hold, and a required first step (write the plan with the plan tool); pair with the wider default kit.
- Now: Partly. Told to plan first, that the workstation is real, and to tick before reporting. Not told about the phone.

**8.27 update_plan inside a scheduled lead run, and where its output goes** (half-wired)

- Control: static/js/apolloDeck.js:516-529 (Plan section)
- Route: routes/apollo_routes.py:332 (team)
- Engine: src/agent_tools/interaction_tools.py:132-202; src/agent_loop.py:12652-12658 (plan_update SSE event)
- Back to the board: none (board plan is static/js/apolloDeckModel.js:47-54, the team list)
- Gap: The tool runs, but its plan_update event is dropped by TaskScheduler._run_agent_loop (task_scheduler.py:6717-6856 handles only delta and tool events) and nothing stores it on the ApolloTask. The board's Plan is the goal plus its delegates, so with no hand-off the plan is just the goal; the tool's own text also says it does nothing without an active plan (agent_loop.py:1863).
- Fix the trace proposed: Handle type plan_update in _run_agent_loop: save the checklist to a new ApolloTask.plan column via src/apollo/runs, return it in tasks.to_dict, and draw it as checkable steps in apolloDeck._drawGoal.
- Now: Fixed. Kept on the task, and drawn as ticks on the board and in the pane.

Notes from the trace of this area: Symptom mapping from this area. (1) '0 tokens' on a local model is by construction: the board's token line is paid-model spend only (static/js/apolloPaneModel.js:65-73, src/apollo/budget.py:103) and is charged only when a run lands (src/apollo/runs.py:332); there is no live token or throughput figure for a goal. (2) 'The plan is just the goal': the board's Plan is the team list, and update_plan output is dropped by the scheduler. (3) 'Nothing handed off or done on the workstation': the deck's Start it sends title and brief only, so the server writes a reading-kit lead (no shell or computer); delegates are cut to the parent's kit; and where Apollo's chat model does name bash for a lead, every command asks, with Computer Use full mode and Auto both ignored because the hire table answers first. The `lead.tools` field is free-form names with no enum, unknown names are dropped silently (src/apollo/goal_lead.py:99-110) and create_task does not echo the kit back. start_run reports True as soon as the run is spawned (src/task_scheduler.py:9275), so refusals, deferrals and timeouts after that point are invisible to the route, and report_failed is reached only from the generic exception path. I did not verify why zero tokens reach the model in the first seconds (endpoint resolution and the run's start are another area); nothing here was executed, all findings are from reading the frozen tree.

## 9. Accounts and isolation

| # | Feature | At cbdd32a | Now | Blocks a goal | Checked |
|---|---|---|---|---|---|
| 9.1 | One Apollo per account, created at signup or first use | Wired | Wired |  | read |
| 9.2 | A name the person chose for Apollo stays | Half-wired | Fixed |  | run |
| 9.3 | Nothing crosses accounts: owner filter on every /api/apollo route and every src/apollo query | Wired | Wired |  | read |
| 9.4 | Task chat session is the owner's own; history and stream routes are owner-checked | Wired | Wired |  | read |
| 9.5 | Account maps to its own Unix account or VM, and to its own phone; routes never take a 'whose' parameter | Wired | Wired |  | read |
| 9.6 | Every person has a workstation and phone by default | Half-wired | Open: your call | yes | read |
| 9.7 | Each person's workstation is a VM of their own, fully isolated from every other person | Half-wired | Open |  | read |
| 9.8 | Workspace assigned at account creation: signup, admin create, startup backfill | Half-wired | Open |  | read |
| 9.9 | Goal lead files live per person; a lead id cannot reach another person's files | Wired | Wired |  | read |
| 9.10 | Admin-only actions (agent review, approve, edit, reject, platform update, rollback) behind require_admin | Wired | Wired |  | read |
| 9.11 | can_use_assistant switches on the Apollo and assistant routers | Wired | Wired |  | read |
| 9.12 | can_use_assistant switched off also stops Apollo's tool and its leads' runs | Half-wired | Partly |  | read |
| 9.13 | Agents talking across different people's fleets (out of scope): nothing allows it | Wired | Wired |  | read |
| 9.14 | Nobody mode never touches Apollo's records | Wired | Wired |  | read |
| 9.15 | No agent registers MCP servers or changes anything an admin owns (out of scope) | Wired | Wired |  | read |

**9.1 One Apollo per account, created at signup or first use** (wired)

- Control: static/js/assistant.js:26 (openAssistantChat; no control at signup, the scheduler seeds it)
- Route: routes/assistant_routes.py:133 (GET /api/assistant/session -> _get_or_create :107)
- Engine: src/task_scheduler.py:9702 (ensure_assistant_defaults; crew row made :9811, is_default_assistant :9833). Also app.py:2040 at startup and src/task_scheduler.py:3294 -> :9441 -> :9698 each loop tick for a new account
- Back to the board: static/js/assistant.js:33 (selectSession on the returned session_id)

**9.2 A name the person chose for Apollo stays** (half-wired)

- Control: static/js/assistant.js:49 (PATCH /api/assistant/settings)
- Route: routes/assistant_routes.py:170
- Engine: src/apollo/seed.py:23 (become_apollo renames only '' or 'Assistant'); name read for the chat at src/apollo/frame.py:213
- Back to the board: static/js/apolloPane.js:153 (shows state.name)
- Gap: The name is kept in the DB and used in the chat frame, but GET /api/apollo/state returns the constant APOLLO_NAME (routes/apollo_routes.py:203), so the pane profile always says Apollo.
- Fix the trace proposed: routes/apollo_routes.py state(): return the owner's default-assistant CrewMember.name (as src/apollo/frame.py:210-213 reads it) instead of APOLLO_NAME.
- Now: Fixed. `GET /api/apollo/state` answers the name the person chose.

**9.3 Nothing crosses accounts: owner filter on every /api/apollo route and every src/apollo query** (wired)

- Control: static/js/apolloPane.js:611 (pane loads every list)
- Route: routes/apollo_routes.py:152 (_owner, called first in every handler :196-:648; 401 for nobody or a sentinel owner)
- Engine: src/apollo/tasks.py:59, notebook.py:44, spaces.py:84, trust.py:146, knows.py:106, fleet.py:99, gaps.py:90 (each filters owner; another person's row answers 404)
- Back to the board: static/js/apolloPane.js:621
- Note: No break found. Queries with no owner filter, each keyed on an id read from an owner-scoped row, none on a caller's id: chat.py:45, chat.py:53 (owner compared at :54), conversations.py:43, fleet.py:66, fleet.py:413, pushback.py:189, seed.py:38, spaces.py:422, rhythm.py:253/315/340, runs.py:152, runs.py:219, runs.py:281. gaps.py:92 (owner=None) and gaps.py:472 read every account's proposals for the admin review, by design. notebook.py:39 stores a tool-supplied task_id unchecked (a pointer only).

**9.4 Task chat session is the owner's own; history and stream routes are owner-checked** (wired)

- Control: static/js/apolloTaskChat.js:73 (open), :78 (history), :210 (send), :267 (steer)
- Route: routes/apollo_routes.py:340 (GET /tasks/{id}/chat); routes/history/history_routes.py:523; routes/chat_routes.py:1872 and :4276
- Engine: src/apollo/chat.py:68 (task_chat: T.get by owner :73, _owned :77 -> 403); routes/session_routes.py:218 (_verify_session_owner) called at history_routes.py:530, chat_routes.py:2104 and :4293
- Back to the board: static/js/apolloTaskChat.js:78 (history drawn in the task chat)

**9.5 Account maps to its own Unix account or VM, and to its own phone; routes never take a 'whose' parameter** (wired)

- Control: static/js/apolloPane.js:613 (computer card), :615 (phone card)
- Route: routes/workstation_routes.py:538 (_mine), :281 (status), :860 (_phone_mine)
- Engine: src/workstation_access.py:278 (workstation_for) -> :173 (account_of) -> workstation/protocol.py:862 (account_name: slug plus sha256 of the exact username); src/phone_runtime.py:27 (phone_for); agent tools: src/agent_tools/workstation_tools.py:1209 (run_in_workstation, owner from the run)
- Back to the board: static/js/apolloPaneModel.js:113

**9.6 Every person has a workstation and phone by default** (half-wired)

- Control: static/js/apolloPane.js:613
- Route: routes/workstation_routes.py:281
- Engine: src/workstation_access.py:193 (may_use) and :304 (not_permitted); src/phone_runtime.py:30
- Back to the board: static/js/apolloPaneModel.js:113 ('Not available to you')
- Gap: can_use_workstation defaults to False for every non-admin (core/auth.py:38), so a signed-up person has no workstation and no phone until an admin grants it; their leads' shell, file and computer tools are refused. Admin accounts are unaffected, so this explains the known symptom only if it was seen on a non-admin account.
- Fix the trace proposed: Owner's policy call: set DEFAULT_PRIVILEGES['can_use_workstation'] True in core/auth.py:38, or have AuthManager.create_user (core/auth.py:545) store it True for new accounts.
- Now: Open: your call. See the calls at the top.

**9.7 Each person's workstation is a VM of their own, fully isolated from every other person** (half-wired)

- Control: none
- Route: routes/workstation_routes.py:502 (POST /backend, operator only)
- Engine: workstation/vm.py:2 (a machine per person, own token); workstation/protocol.py:652 (auto: VM on KVM, else container); src/workstation_access.py:397 (placement own or shared)
- Back to the board: none
- Gap: A VM per person holds only on a KVM host with placement 'own'. Without KVM, or with backend 'container' or placement 'shared', people are Unix accounts on one machine with sudo off. An admin may watch any person's screen (routes/workstation_routes.py:586-604) and admin accounts are admitted to every person's projects folder (src/workstation_access.py:178).
- Fix the trace proposed: None in code if the admin exceptions are intended; otherwise have status_for state the wall in force (hypervisor or Unix accounts) so the pane can say it.
- Now: Open.

**9.8 Workspace assigned at account creation: signup, admin create, startup backfill** (half-wired)

- Control: none (signup and Add user forms; no workspace control)
- Route: routes/auth_routes.py:362 (signup), :700 (admin create); app.py:1879 (startup provision_all)
- Engine: routes/auth_routes.py:224 (_make_their_workspace) -> src/workstation_access.py:820 (provision_home) -> :799 (ensure_ready, the daemon's ensure)
- Back to the board: none (failure only logged at src/workstation_access.py:830; pane card shows state via static/js/apolloPaneModel.js:113)
- Gap: (1) provision_home returns None for every non-admin because routes_tools needs can_use_workstation, off by default (src/workstation_access.py:826, core/auth.py:38). (2) signup and admin create pass body.username as typed while the account is stored lowercased (core/auth.py:519), so 'Ann' fails the privilege lookup or would hash to a different Unix account (protocol.py:874). (3) POST /api/auth/setup (auth_routes.py:272) never calls it. (4) Granting the privilege later (auth_routes.py:705) does not provision. A permitted person still gets a home lazily at the first tool call.
- Fix the trace proposed: routes/auth_routes.py: pass body.username.strip().lower() at :362 and :700; call _make_their_workspace(username, auth_manager) in first_run_setup after mark_setup_complete and in the privileges PUT when can_use_workstation turns on.
- Now: Open.

**9.9 Goal lead files live per person; a lead id cannot reach another person's files** (wired)

- Control: static/js/apolloDeck.js:184 (POST /api/apollo/tasks makes the goal and its lead)
- Route: routes/apollo_routes.py:242
- Engine: src/apollo/tasks.py:106 -> src/apollo/goal_lead.py:201 (write) -> :72 (root: <data>/apollo_goal_leads/<project_folder(owner)>); read at src/agents/catalogue.py:128-130 -> goal_lead.py:229 (id must fullmatch goal-[0-9a-f]{20} at :64/:231, path built from the caller's owner)
- Back to the board: routes/apollo_routes.py:214 (_led adds lead_name to the card)

**9.10 Admin-only actions (agent review, approve, edit, reject, platform update, rollback) behind require_admin** (wired)

- Control: static/js/apolloPane.js:480 (Approve), :472 (edit), :486 (Reject), :506 (update), :524 (rollback); list fetched at :619
- Route: routes/apollo_routes.py:597, :606, :613, :625, :632, :644 (require_admin is the first line of each: :602, :608, :617, :627, :636, :646)
- Engine: core/middleware.py:128 (require_admin); src/apollo/gaps.py:470, :491, :530, :550, :131, :590
- Back to the board: static/js/apolloPane.js:445 (_review says the result); a non-admin gets 403 'Admin only' (core/middleware.py:157), which :619 reads as null so no review section is drawn

**9.11 can_use_assistant switches on the Apollo and assistant routers** (wired)

- Control: static/js/admin.js:85 (per-person switch); static/js/ui_visibility.js:166 (everyone switch)
- Route: routes/apollo_routes.py:148-150; routes/assistant_routes.py:87-91
- Engine: src/tool_privileges.py:104 (everyone_switch), :171 (tool_privilege)
- Back to the board: src/tool_privileges.py:112 (off_sentence, 403)

**9.12 can_use_assistant switched off also stops Apollo's tool and its leads' runs** (half-wired)

- Control: static/js/admin.js:85
- Route: none (agent tool path: src/tool_execution.py:1809)
- Engine: src/tool_privileges.py:61 (withholds frozenset()); src/tool_privileges.py:236 (held_by_switch)
- Back to the board: none
- Gap: With the switch off (non-default) the routes refuse, but the apollo tool is still offered in any Agent-mode chat (src/tool_policy.py:137, nothing withholds it) and can create and start goals. A lead's run is held by can_use_tasks, not can_use_assistant (tool_privileges.py:242-244), and a run skipped that way (src/task_scheduler.py:4058-4062, :5008) never calls runs.report_failed, so the goal stays Working with 0 tokens.
- Fix the trace proposed: src/tool_privileges.py: TOOL_PRIVILEGES['can_use_assistant'] = ('Apollo', frozenset({'apollo','fleet'})); in held_by_switch use can_use_assistant for a hire that leads an ApolloTask; in TaskScheduler._skip_switched_off call src.apollo.runs.report_failed with the sentence.
- Now: Partly. A run skipped by a switch now tells the goal. The `apollo` tool is still offered with the assistant switched off.

**9.13 Agents talking across different people's fleets (out of scope): nothing allows it** (wired)

- Control: none
- Route: none (fleet tool only; routes/chat_routes.py:2488 withholds fleet from every chat turn)
- Engine: src/apollo/fleet_tool.py:42-55 (task found from the run's own session and owner, never from arguments), :123 (owner from ctx); src/apollo/fleet.py:188 (get_agent(owner, ...)), :205 (child made for the same owner); src/agents/summon.py:99; src/agent_tools/session_tools.py:206 (send_to_session needs an exact owner match)
- Back to the board: routes/apollo_routes.py:332 (team view, owner-scoped at src/apollo/fleet.py:241)

**9.14 Nobody mode never touches Apollo's records** (wired)

- Control: none (Nobody toggle not traced)
- Route: routes/chat_routes.py:2558-2564 (apollo and fleet withheld in an incognito turn)
- Engine: src/apollo/tool.py:162-164 (keeps_nothing refuses every action)
- Back to the board: src/apollo/tool.py:164 (the refusal sentence returned to the model)

**9.15 No agent registers MCP servers or changes anything an admin owns (out of scope)** (wired)

- Control: none
- Route: none
- Engine: src/apollo/goal_lead.py:50 and :108 (a written lead never holds a tool with the admin_change effect; manage_mcp carries it at src/tool_capabilities.py:388-398); src/tool_execution.py:1613 (admin-only tools refused to a non-admin owner)
- Back to the board: none

Notes from the trace of this area: Owner scoping in src/apollo and routes/apollo_routes.py is consistent; I found no cross-account read or write. Nothing in this area explains the known symptom on an admin account. Three things outside strict isolation that I passed while tracing, worth a look by whoever owns the run path: (1) a lead Apollo writes gets DEFAULT_TOOLS = web_search, web_fetch, read_file, ls, update_plan when the model names no tools (src/apollo/goal_lead.py:47), so no shell, write or computer tool is in its kit and 'nothing done on the workstation' follows; (2) runs.report_failed fires only for a run with status error (src/task_scheduler.py:4845-4850), so any 'skipped' lead run (switch held, a parked run in flight, admin-only refusal) leaves the goal reading Working; (3) a new account's Apollo chat takes its model from the scheduled-task chain (src/task_scheduler.py:9014, :9731), which is empty on an install with none set, and runs.apollos_model then returns (None, None) (src/apollo/runs.py:95-97). Smaller: there is no unique constraint on one default assistant per owner; ensure_assistant_defaults is check-then-insert and duplicates are only swept at startup (src/task_scheduler.py:3141). I could not import the tree in this environment (no fastapi), so tool-kit claims rest on reading, not on a run.
