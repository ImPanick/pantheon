# SPDX-License-Identifier: AGPL-3.0-or-later
"""A first message costs a local model what the message needs.

On a local server every token of a request is time before the first word.
Measured 2026-12-26 with a stand-in browser server and the Qwen vocabulary
(`scripts/first_message_cost.py`): "hello" in Agent mode, as a new install sets
it up, sent 11,760 tokens, 41 tools of which 35 drove a browser nobody had
mentioned. It sends the greeting now, and an ordinary first question a third
of what it did.

Every turn below is the product's own loop against a scripted model. What a
request asks for still arrives, which is the other half of each check.
"""
import asyncio
import json

import pytest

import src.agent_loop as al
from routes import chat_routes  # noqa: F401 - the route's boilerplate is read as it sends it
from src import casual_signal, reasoning_effort
from src.chat_formatting import MARKDOWN_RULES
from src.context_budget import tool_schema_tokens
from src.context_compactor import PROMPT_CUT_NOTICE
from src.mcp_manager import McpManager
from src.message_reactions import with_reactions
from src.model_context import estimate_tokens
from src.prompt_security import UNTRUSTED_CONTEXT_POLICY, own_context_message
from src.tool_index import FIND_TOOLS, asks_for_the_browser
from src.tool_policy import WEB_TOOL_NAMES, ToolPolicy

LOCAL = "http://127.0.0.1:9/v1"
BROWSER = "mcp__builtin_browser__"
# The real server's names, with the ones a narrow turn wants first in the middle.
_BROWSER_NAMES = ("close resize console_messages evaluate drop find fill_form press_key type "
                  "mouse_move_xy mouse_wheel navigate navigate_back network_requests run_code_unsafe "
                  "take_screenshot snapshot click drag hover select_option tabs wait_for").split()


def _manager(*, browser=True, tracker=False, instructions=None):
    mgr = McpManager()

    def serve(sid, name, tools, words):
        mgr._connections[sid] = {"name": name, "status": "connected", "instructions": instructions}
        mgr._tools[sid] = [{
            "name": t, "description": f"{t.replace('_', ' ')} on the page. " + "word " * words,
            "input_schema": {"type": "object", "properties": {
                "target": {"type": "string", "description": "What to act on. " + "more " * words}}},
        } for t in tools]
    if browser:
        serve("builtin_browser", "Built-in: Browser", [f"browser_{n}" for n in _BROWSER_NAMES], 60)
    if tracker:
        serve("tracker", "Tracker", ["file_issue", "list_issues"], 5)
    return mgr


@pytest.fixture
def loop(monkeypatch, tmp_path):
    """Drive one turn; answers the requests the model was sent."""
    from core import auth
    from tests.helpers.signed_in import people

    saved = getattr(auth, "_SHARED_AUTH_MANAGER", None)
    auth.register_shared_auth_manager(people(str(tmp_path), admin="ada", members=("ben",)))

    def drive(message="hello", *, messages=None, manager=None, window=32768, model=None,
              offer="both", **kwargs):
        monkeypatch.setattr(al, "get_mcp_manager", lambda: manager)
        monkeypatch.setattr(al, "is_local_endpoint", lambda url: True)
        monkeypatch.setattr("src.model_context.budget_context_basis",
                            lambda *a, **k: (window, "reported" if window else "fallback"))
        asked = []
        monkeypatch.setattr("src.model_context.budget_context_for_model",
                            lambda *a, **k: asked.append(a) or window or k.get("fallback") or 0)
        monkeypatch.setattr(al, "_agent_route_schema_offer",
                            lambda *a, **k: offer)
        sent = []

        async def scripted(candidates, msgs, **kw):
            # What a candidate is really sent is made for it, by the same
            # factory the transport asks (`stream_llm_with_fallback`).
            made = kw["candidate_request_factory"](0, *candidates[0])
            made = (await made if hasattr(made, "__await__") else made) or {}
            msgs, kw = made.get("messages", msgs), {**kw, **(made.get("kwargs") or {})}
            sent.append({"messages": list(msgs), "tools": list(kw.get("tools") or []),
                         "names": {t["function"]["name"] for t in kw.get("tools") or []},
                         "max_tokens": kw.get("max_tokens"), "window_asked": len(asked),
                         "effort": reasoning_effort.current_level()})
            yield "data: " + json.dumps({"delta": "All right."}) + "\n\n"
            yield "data: [DONE]\n\n"

        monkeypatch.setattr(al, "stream_llm_with_fallback", scripted)

        async def collect():
            async for _ in al.stream_agent_loop(
                    LOCAL, model or "some-local-model",
                    messages or [{"role": "user", "content": message}],
                    max_rounds=1, owner="ada", prompt_type="agent", context_length=window or None,
                    tool_policy=ToolPolicy(), **kwargs):
                pass

        asyncio.run(collect())
        return sent

    yield drive
    auth.register_shared_auth_manager(saved)


def _as_the_route_sends(text, persona=None):
    """What `build_chat_context` puts in front of an Agent turn's first message."""
    system = ([persona] if persona else []) + [UNTRUSTED_CONTEXT_POLICY, MARKDOWN_RULES]
    return with_reactions([{"role": "system", "content": s} for s in system]
                          + [{"role": "user", "content": text}])


# ── a greeting ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("greeting", [
    "hello", "Good morning!", "hola", "¡Hola!", "Bonjour", "guten Tag", "привет", "こんにちは", "你好",
    "hey, quick question", "hi there, how are you?", "thanks so much for your help", "hey claude"])
def test_a_greeting_with_the_web_switch_on_is_sent_as_a_greeting(loop, greeting):
    """Web is on by default in Agent mode; a switch left on is not a request."""
    sent = loop(manager=_manager(), messages=_as_the_route_sends(greeting),
                forced_tools=set(WEB_TOOL_NAMES))
    assert [m["content"] for m in sent[0]["messages"]] == [greeting]
    assert sent[0]["tools"] == []


@pytest.mark.parametrize("text,tool", [
    ("hey emails", "list_emails"), ("hey weather Paris", "web_search"), ("hi, calendar?", "manage_calendar")])
def test_a_greeting_that_names_a_job_is_the_job(loop, text, tool):
    sent = loop(text, forced_tools=set(WEB_TOOL_NAMES))
    assert tool in sent[0]["names"]


@pytest.mark.parametrize("text", [
    "hola, mis correos", "hola correos", "hey bitcoin price", "good morning, what's on today",
    "hey how's my day today", "test the login page", "hi can you rename the last twelve chats", "你好请帮我查天气",
    # One word is a name only where it is written as one and is not a question.
    "hello, reminders?", "hey bash", "yo plex", "Hallo, Kalender?",
    # "it" and "this" point at something, which a greeting never does.
    "test it", "test this again", "test again", "hey, can you help me with this?", "hi, is it that one?"])
def test_words_of_substance_after_a_greeting_are_a_request(text):
    assert casual_signal._is_casual_low_signal(text) is False


@pytest.mark.parametrize("text", ["hello world", "hey Sam", "hi Claude!", "test", "testing...", "thanks again"])
def test_words_that_only_address_somebody_are_still_a_greeting(text):
    assert casual_signal._is_casual_low_signal(text) is True


_ASKED = [{"role": "user", "content": "add a dentist appointment to my calendar"},
          {"role": "assistant", "content": "Tuesday at 9 is free. Shall I book it?"}]


@pytest.mark.parametrize("answer", [
    "yes", "yes please", "go on", "please do", "hey yes", "hi, go on", "thanks, yes", "thanks, go ahead",
    "good morning, yes please", "yo do it", "sí", "hola, sí", "danke, ja", "bonjour, oui", "привет, да"])
def test_a_yes_behind_a_greeting_is_the_answer(loop, answer):
    """The question it answers names the tools; the greeting ahead of it does not take them away."""
    names = loop(messages=[*_ASKED, {"role": "user", "content": answer}])[0]["names"]
    assert "manage_calendar" in names


def test_a_yes_is_read_with_the_persons_words_and_not_with_our_notes():
    """The note Pantheon adds to a turn names mail, dates and lists of its own."""
    from src.prompt_security import turn_note_message
    talk = [{"role": "user", "content": "add a dentist appointment to my calendar"}, _ASKED[1],
            turn_note_message("Unread email, notes and tasks from other chats."), {"role": "user", "content": "yes"}]
    asked = al._classify_agent_request(talk, "yes")
    assert asked["retrieval_query"] == "add a dentist appointment to my calendar"
    assert asked["domains"] == {"notes_calendar_tasks"}


@pytest.mark.parametrize("text", ["list the files in /tmp/old", "which folders are here", "what repos do I have"])
def test_several_files_are_file_work_as_one_is(loop, text):
    assert "ls" in loop(text)[0]["names"]


@pytest.mark.parametrize("words", ["thanks!", "hello?", "good morning", "gracias", "hey Sam"])
def test_a_greeting_later_in_a_talk_keeps_the_talk_and_asks_for_nothing(loop, words):
    sent = loop(messages=[*_ASKED, {"role": "user", "content": words}])[0]
    assert "Shall I book it?" in _prompt(sent)
    assert "manage_calendar" not in sent["names"]


def test_a_character_answers_a_hello_as_itself(loop):
    """The short request drops what every turn carries, never what the person set."""
    persona = "You are Ahab. Speak like a whaler."
    sent = loop(messages=_as_the_route_sends("hello", persona), forced_tools=set(WEB_TOOL_NAMES))
    assert [m["content"] for m in sent[0]["messages"]] == [persona, "hello"]


@pytest.mark.parametrize("turn", [
    [{"role": "user", "content": [{"type": "text", "text": "hey"},
                                  {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}]}],
    [own_context_message("skill", "How we greet a client."), {"role": "user", "content": "hello"}],
])
def test_a_greeting_that_brings_something_keeps_it(loop, turn):
    sent = loop(messages=turn)
    said = json.dumps(sent[0]["messages"])
    assert ("image_url" in said) or ("How we greet a client" in said)


def test_a_caller_with_tools_of_its_own_keeps_them(loop):
    """Apollo's chat pins its tools and sends its own frame ahead of a hello."""
    assert "apollo" in loop("hello", pinned_tools={"apollo"})[0]["names"]


def test_a_model_that_thinks_is_not_cut_short_on_a_hello(loop):
    """The reply was held to 128 tokens, which a reasoning pass spends first."""
    assert loop("hello")[0]["max_tokens"] >= 1024
    assert loop("hello", max_tokens=900)[0]["max_tokens"] == 900


@pytest.mark.parametrize("chosen,used", [("auto", "off"), ("high", "high")])
def test_a_greeting_is_answered_without_a_reasoning_pass_unless_one_was_chosen(loop, chosen, used):
    with reasoning_effort.turn_scope(chosen):
        assert loop("hello")[0]["effort"] == used
        assert reasoning_effort.current_level() == chosen


# ── an ordinary question ─────────────────────────────────────────────────────

@pytest.mark.parametrize("window", [32768, 8192, 0])
def test_a_question_is_not_sent_the_browser(loop, window):
    sent = loop("What is the capital of France?", manager=_manager(), window=window,
                forced_tools=set(WEB_TOOL_NAMES))
    names = sent[0]["names"]
    assert not {n for n in names if n.startswith(BROWSER)}
    assert {FIND_TOOLS, *WEB_TOOL_NAMES} <= names


def test_a_server_the_person_connected_is_still_on_hand(loop):
    sent = loop("What is the capital of France?", manager=_manager(tracker=True))
    assert {"mcp__tracker__file_issue", "mcp__tracker__list_issues"} <= sent[0]["names"]


@pytest.mark.parametrize("text", [
    "open the site example.com and click the first link", "take a screenshot of example.com",
    "go to example.com and tell me what the banner says", "fill out the contact form on our page",
    "use the browser to check the page", "navigate to our staging page",
    "log into github.com and star the repo", "log in to my router's page", "sign in to our portal",
    "scroll down the page and tell me what the footer says", "test my website's signup flow",
    "check if the login button works on http://localhost:3000", "book me a table on opentable.com for friday",
    "abre el navegador y entra en example.com", "ouvre le navigateur et va sur example.com",
    "открой браузер", "打开浏览器", "ブラウザを開いて"])
def test_words_for_a_page_bring_the_browser(loop, text):
    assert asks_for_the_browser(text)
    names = loop(text, manager=_manager())[0]["names"]
    assert {BROWSER + "browser_" + n for n in ("navigate", "snapshot", "click", "type")} <= names


@pytest.mark.parametrize("text", [
    "What is the capital of France?", "write a login page in html", "why does my test fail on the website build",
    "summarise https://example.com/article", "what is a browser cookie policy for my book",
    "add a sign in button to src/app.js", "scroll through my notes"])
def test_words_about_pages_do_not_all_mean_working_one(text):
    assert asks_for_the_browser(text) is ("browser" in text)


@pytest.mark.parametrize("window", [8192, 0])
def test_the_browser_keeps_to_what_the_window_has_left(loop, window):
    """It was added after the budget was spent, all of it, whatever the room."""
    narrow = loop("use the browser to check the page", manager=_manager(), window=window)[0]["names"]
    wide = loop("use the browser to check the page", manager=_manager(), window=32768)[0]["names"]
    assert len({n for n in narrow if n.startswith(BROWSER)}) < len(_BROWSER_NAMES) / 2
    assert {n for n in narrow if n.startswith(BROWSER)} < {n for n in wide if n.startswith(BROWSER)}


def test_find_tools_reaches_the_browser_when_no_words_did():
    from src.tools.system import find_tool_matches
    served = {f"{BROWSER}browser_{n}": f"{n.replace('_', ' ')} on the page" for n in _BROWSER_NAMES}
    found = [f["name"] for f in find_tool_matches("click a button in the browser", mcp_tools=served)]
    assert f"{BROWSER}browser_click" in found


@pytest.mark.parametrize("text", [
    "read notes.txt and fix the typo", "what does src/tasks.py do", "add a line to calendar.md"])
def test_a_file_called_by_its_name_brings_the_tools_that_open_it(loop, text):
    """"notes.txt" was read as the notes, and nothing offered could open a file."""
    names = loop(text)[0]["names"]
    assert {"read_file", "edit_file"} <= names
    assert not {"manage_notes", "manage_calendar"} & names


@pytest.mark.parametrize("text", ["what is next.js", "see https://example.com/a/index.html", "write to ann@files.sh"])
def test_an_address_or_a_library_is_not_a_file(text):
    turn = [{"role": "user", "content": text}]
    assert "files" not in al._classify_agent_request(turn, text)["domains"]


# ── a tool is described once ─────────────────────────────────────────────────

def _prompt(request):
    return "\n".join(m["content"] for m in request["messages"] if isinstance(m["content"], str))


def test_a_native_turn_is_not_told_a_server_s_tools_twice(loop):
    ask = "What is the capital of France?"
    native = loop(ask, manager=_manager(browser=False, tracker=True), offer="native")[0]
    assert "mcp__tracker__file_issue" in native["names"]
    assert "mcp__tracker__file_issue" not in _prompt(native)
    # Where nobody has said which way this server calls tools, the text stays.
    either = loop(ask, manager=_manager(browser=False, tracker=True))[0]
    assert "mcp__tracker__file_issue" in _prompt(either)


def test_a_native_turn_still_hears_what_only_the_block_says():
    mgr = _manager(browser=False, tracker=True, instructions="File one issue at a time.")
    mgr._connections["wiki"] = {"name": "wiki", "status": "error", "error": "Connection closed"}
    mgr._tools["wiki"] = []
    block = mgr.get_tool_descriptions_for_prompt({}, channel="native")
    assert "Tracker" in block and "File one issue at a time." in block
    assert "NOT answering" in block and "wiki" in block
    assert "file_issue" not in block


# ── a narrow window ──────────────────────────────────────────────────────────

_RULE = "AFTER A TOOL FAILS"   # one line of the agent's base rules, well past the start


@pytest.mark.parametrize("window", [8192, 0])
def test_instructions_that_do_not_fit_twice_are_sent_once_and_whole(loop, window):
    """Each tool in the text and again as a schema outgrew a narrow window, and
    the prompt was cut to its first 2,000 characters: the rules went with it."""
    sent = loop("read notes.txt and fix the typo", window=window)[0]
    said = _prompt(sent)
    assert PROMPT_CUT_NOTICE.strip() not in said
    assert _RULE in said and "<tool_call>" in said and MARKDOWN_RULES in said
    assert {"read_file", "edit_file"} <= sent["names"]


@pytest.mark.parametrize("window", [32768, 8192, 0])
def test_fitting_the_prompt_does_not_ask_the_server_its_window_again(loop, window):
    """A server that does not answer is waited for each time it is asked."""
    assert loop("read notes.txt and fix the typo", window=window)[0]["window_asked"] <= 1


def test_the_short_form_is_never_sent_where_the_text_is_the_only_way_in(loop):
    said = _prompt(loop("fix the typo in notes.txt", window=8192, offer="fenced")[0])
    assert al._COMPACT_PREAMBLE_EITHER not in said and al._COMPACT_PREAMBLE not in said


def test_a_window_with_room_keeps_every_tool_in_the_text(loop):
    """Where nobody has said how this server calls tools, the text is the other way in."""
    said = _prompt(loop("read notes.txt and fix the typo")[0])
    assert "```read_file" in said and _RULE in said


def test_a_long_character_does_not_push_the_agents_rules_out(loop):
    persona = "Always follow the house style. " + "Name the source of every figure. " * 110
    said = _prompt(loop(messages=_as_the_route_sends("What is the capital of France?", persona), window=0)[0])
    assert persona.strip() in said and _RULE in said


def test_a_long_message_and_its_tools_stay_inside_a_narrow_window(loop):
    """The schemas share the window with the messages, and were not counted."""
    asked = "write a python script that totals these. "
    sent = loop(asked + "12.50 lunch, 3.10 coffee, 40.00 train. " * 400, window=8192)[0]
    size = estimate_tokens(sent["messages"]) + tool_schema_tokens(sent["tools"])
    assert size * al._ESTIMATED_TO_REAL < 8192
    assert asked in _prompt(sent) and "python" in sent["names"]


# ── the same set from turn to turn ───────────────────────────────────────────

def test_a_follow_up_is_sent_the_same_tools_and_prompt(loop):
    first = {"role": "user", "content": "What is the capital of France?"}
    turn = dict(manager=_manager(tracker=True), forced_tools=set(WEB_TOOL_NAMES), session_id="light-1")
    one = loop(messages=[first], **turn)[0]
    two = loop(messages=[first, {"role": "assistant", "content": "Paris."},
                         {"role": "user", "content": "And of Spain?"}], **turn)[0]
    assert two["tools"] == one["tools"]
    assert two["messages"][0] == one["messages"][0]


# ── a machine answers to its name ────────────────────────────────────────────

@pytest.mark.parametrize("text,asked", [("why is box so slow", True), ("what goes in a toolbox", False)])
def test_a_host_called_by_its_name_brings_the_tool_that_asks_it(loop, monkeypatch, text, asked):
    """Set up under Host access and never drawn on the map, it was not known by
    name: the question went out with nothing that could ask the machine."""
    from src import hosts
    row = {"id": "h1", "name": "box", "owner": "ada", "enabled": True, "backend": "netagent"}
    monkeypatch.setattr(hosts, "list_hosts", lambda *a, **k: [row])
    monkeypatch.setattr("src.agent_tools.hosts_tools.withheld_because", lambda owner: None)
    assert ("host" in loop(text, session_id=f"light-host-{asked}")[0]["names"]) is asked
