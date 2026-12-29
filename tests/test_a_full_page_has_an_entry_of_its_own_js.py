# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B3000`, `B3002`: the history of a full page, driven under node.

Network, Boards and Code are pages at a `#hash` of their own. Here the real
`static/js/backStack.js` runs against the browser-like history of
`test_one_back_stack_js.py`: opening a page is one entry, closing it takes that
entry off, leaving it for something else keeps it to come back to, and every
change of the address is said, whoever wrote it. What a person sees of it is
`test_a_page_is_left_when_you_go_somewhere_else_in_a_browser.py`.
"""

import json
import shutil
import subprocess

import pytest

from test_one_back_stack_js import _PREAMBLE, ROOT, _run, box  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

_PAGES = _PREAMBLE + r"""
const heard = [];
document.addEventListener('pantheon:address', (e) => heard.push(e.detail.hash));
B.configure({ chatHash: () => '#chatA' });
B.init(); B.ready(); await settle();
"""


def _case(box, script):  # noqa: F811
    return _run(box, _PAGES, script)


def test_a_page_is_one_entry_and_closing_it_leaves_nothing_of_it(box):  # noqa: F811
    o = _case(box, """
        up('calendar-modal'); await step();
        const went = B.goPage('#/network'); await step(); await settle();
        const page = { ...top(), calendar: isUp('calendar-modal') };
        B.closePage(); await settle(); await step();
        out({ went, page, closed: top(), heard });
    """)
    assert o["went"] is True
    assert o["page"]["url"] == "/#/network" and o["page"]["calendar"] is False, "a window does not stand over a page opened after it"
    assert o["closed"]["url"] == "/#chatA"
    assert o["heard"] == ["#/network", "#chatA"]


def test_leaving_for_a_window_keeps_the_page_to_come_back_to(box):  # noqa: F811
    o = _case(box, """
        B.goPage('#/network'); await step();
        B.leavePage(); up('calendar-modal'); await step();
        const over = top();
        pressBack(); await settle(); await step();
        const chat = { ...top(), calendar: isUp('calendar-modal') };
        pressBack(); await settle(); await step();
        out({ over, chat, page: top(), heard });
    """)
    assert o["over"]["url"] == "/calendar#chatA", "the window is over the chat, not over the page"
    assert o["chat"]["url"] == "/#chatA" and o["chat"]["calendar"] is False
    assert o["page"]["url"] == "/#/network"
    assert o["heard"] == ["#/network", "#chatA", "#/network"]


def test_the_chat_a_tile_opens_is_the_same_step_as_leaving(box):  # noqa: F811
    """Apollo's tile leaves the page, then opens Apollo's chat: one Back is the page."""
    o = _case(box, """
        B.goPage('#/network'); await step();
        B.leavePage(); B.chatSwitched('apollo', { push: true }); await step();
        const there = top();
        pressBack(); await settle(); await step();
        out({ there, back: top() });
    """)
    assert o["there"]["url"] == "/#apollo" and o["back"]["url"] == "/#/network"


def test_closing_a_page_opened_from_another_or_by_a_link_is_the_chat(box):  # noqa: F811
    o = _case(box, """
        B.goPage('#/boards'); await step(); B.goPage('#/network'); await step();
        B.closePage(); await settle(); await step();
        const over = top();
        location.hash; history.replaceState(null, '', '/#/code'); await step();   // written by nobody's press
        B.closePage(); await settle(); await step();
        out({ over, link: top(), left: H.left });
    """)
    assert o["over"]["url"] == "/#chatA" and o["link"]["url"] == "/#chatA" and o["left"] is False


def test_closing_a_page_twice_before_the_browser_answers_goes_back_once(box):  # noqa: F811
    """`B3321`. Escape on Code closes it through its own module and through
    `pages.js`. `history.back()` lands a task later, so the second call still
    read the page's address and went back again: past the first entry, out of
    the app. The same page opened again closes as it did."""
    o = _case(box, """
        B.goPage('#/code'); await step();
        const before = H.backs;
        B.closePage(); B.closePage(); await settle(); await step();
        const twice = { ...top(), left: H.left, backs: H.backs - before };
        B.goPage('#/code'); await step(); B.closePage(); await settle(); await step();
        out({ twice, again: top(), left: H.left });
    """)
    assert o["twice"]["left"] is False, "closing a page left the app"
    assert o["twice"]["backs"] == 1 and o["twice"]["url"] == "/#chatA"
    assert o["again"]["url"] == "/#chatA" and o["left"] is False


def test_another_page_opened_while_one_closes_can_still_be_closed(box):  # noqa: F811
    """`B3321` lets be only the entry already being left. Where the browser drops
    that step back, a page opened next closes as any other."""
    o = _case(box, """
        B.goPage('#/code'); await step();
        const real = history.back;
        history.back = () => {};                          // the browser drops it
        B.closePage(); await settle(); await step();
        const dropped = top();
        history.back = real;
        B.goPage('#/network'); await step();
        B.closePage(); await settle(); await step();
        out({ dropped, other: top(), left: H.left });
    """)
    assert o["dropped"]["url"] == "/#/code"
    assert o["other"]["url"] == "/#chatA" and o["left"] is False


def test_an_address_written_without_a_hashchange_is_said(box):  # noqa: F811
    """A new chat and a chat switch write the address with `replaceState` and
    `pushState`, which fire nothing: the page they left stayed up."""
    o = _case(box, """
        B.goPage('#/network'); await step();
        history.replaceState(null, '', '/');
        const fresh = heard.slice();
        history.replaceState(null, '', '/');            // the same again is no news
        out({ fresh, all: heard });
    """)
    assert o["fresh"] == ["#/network", ""] and o["all"] == o["fresh"]


def test_a_page_with_something_unsaved_asks_before_back_takes_it(box):  # noqa: F811
    o = _case(box, """
        B.goPage('#/network'); await step();
        let asked = 0; let holds = true;
        B.configure({ pageAsks: () => { if (!holds) return false; asked += 1; return true; } });
        pressBack(); await settle(); await step();
        const kept = { ...top(), asked };
        holds = false;
        pressBack(); await settle(); await step();
        out({ kept, gone: top(), asked });
    """)
    assert o["kept"]["url"] == "/#/network" and o["kept"]["asked"] == 1
    assert o["gone"]["url"] == "/#chatA" and o["asked"] == 1


def test_beside_code_is_only_while_the_conversation_shows():
    """`B3220` stands the chat beside Code; `B3000` says nothing opens hidden behind
    a page. So a chat stays beside Code only where a person sees it there."""
    got = subprocess.run(["node", "--input-type=module", "-e", """
        const root = { dataset: {} };
        globalThis.document = { documentElement: root };
        const { besideCode } = await import('./static/js/backStack.js');
        const at = (hash, codeLayout, codeConversation) => {
          globalThis.location = { hash };
          root.dataset = { codeLayout, codeConversation };
          return besideCode();
        };
        console.log(JSON.stringify([
          at('#/code/p/a.py', 'split'), at('#/code', 'compact', 'open'), at('#/code', 'focus', 'open'),
          at('#/code', 'compact'), at('#/code', 'focus'), at('#/code'), at('#/codex', 'split'), at('#chatA', 'dock'),
          at('#/network', 'split')]));
    """], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert got.returncode == 0, got.stderr
    assert json.loads(got.stdout) == [True, True, True, False, False, False, False, False, False]


def test_one_list_says_which_addresses_are_pages():
    got = subprocess.run(["node", "--input-type=module", "-e", """
        const { isPageHash } = await import('./static/js/backStack.js');
        console.log(JSON.stringify(['#/network', '#/network/ab-1', '#/boards/PAN/PAN-3', '#/code', '#/codex', '#abc', '', '#/chats/shared/1'].map(isPageHash)));
    """], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert got.returncode == 0, got.stderr
    assert json.loads(got.stdout) == [True, True, True, True, False, False, False, False]
    for module in ("sessions.js", "init.js"):
        text = (ROOT / "static" / "js" / module).read_text(encoding="utf-8")
        assert "(code|" not in text and "isPageHash" in text, f"{module} keeps no list of its own"
