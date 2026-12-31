# SPDX-License-Identifier: AGPL-3.0-or-later
"""Apollo's deck starts a goal on the model picked in the model picker.

The owner's test on Cybertooth (2026-12-04): he stopped a goal, picked Gemma 4
E4B, and started it again. The goal ran on the model Apollo's chat was on, and
then on the Background Tasks model: the deck never told the goal what he had
picked, and the picker read "Select model" over Apollo's chat.

Driven under node: `goalPick` on its own (the open chat's model, else the model
last picked while that chat was open, else a new chat's pending pick), then the
deck's New goal and Run again sending it.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_tool_effect_surfaces_js import _make_sandbox, _run  # noqa: E402
from test_apollos_deck_shows_the_plan_and_who_is_on_it_js import DECK, _PREAMBLE, _SHIM, _STUBS  # noqa: E402
import test_apollos_board_ticks_the_plan_follows_the_run_and_stops_js as board_js  # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

GEMMA = "google/gemma-4-e4b"
URL = "http://cybertooth:1234/v1/chat/completions"


@pytest.fixture(scope="module")
def box(tmp_path_factory):
    return _make_sandbox(tmp_path_factory.mktemp("apollopick"), DECK, _SHIM, _STUBS)


def test_the_pick_is_the_open_chats_model_then_the_last_pick_in_it_then_a_pending_one(box):
    o = _run(box, "const M = await import('./apolloDeckModel.js');\n"
                  "const out = (o) => console.log(JSON.stringify(o));\n", f"""
        const last = {{ model: '{GEMMA}', endpoint_url: '{URL}', session_id: 'apollo-chat' }};
        out({{
          open: M.goalPick({{ sessions: [{{ id: 'apollo-chat', model: 'glm-4.6v-flash', endpoint_url: '{URL}' }}],
                              currentId: 'apollo-chat', last }}),
          unlisted: M.goalPick({{ sessions: [], currentId: 'apollo-chat', last }}),
          elsewhere: M.goalPick({{ sessions: [], currentId: 'apollo-chat',
                                   last: {{ ...last, session_id: 'another-chat' }} }}),
          pending: M.goalPick({{ pending: {{ modelId: 'qwen/qwen3.8-27b', url: '' }} }}),
          none: M.goalPick({{}}),
        }});
    """)
    assert o["open"] == {"model": "glm-4.6v-flash", "endpoint_url": URL}
    assert o["unlisted"] == {"model": GEMMA, "endpoint_url": URL}
    assert o["elsewhere"] is None, "a pick made in another chat is not this goal's"
    assert o["pending"] == {"model": "qwen/qwen3.8-27b", "endpoint_url": None}
    assert o["none"] is None


@pytest.fixture(scope="module")
def board_box(tmp_path_factory):
    return _make_sandbox(tmp_path_factory.mktemp("apollopickboard"), DECK, board_js._SHIM, board_js._STUBS)


def test_new_goal_sends_the_model_picked(box):
    o = _run(box, _PREAMBLE, f"""
        globalThis.__pantheonLastPickedRoute = {{ model: '{GEMMA}', endpoint_url: '{URL}', session_id: '' }};
        server.tasks = [];
        server.created = GOAL;
        D.mountDeck();
        await settle();
        const deck = document.getElementById('apollo-deck');
        const form = deck.querySelector('.apo-newgoal');
        const [title] = form.querySelectorAll('.apo-input');
        title.value = 'Workstation prep-checks';
        form.dispatchEvent({{ type: 'submit', preventDefault() {{}} }});
        await settle();
        const made = log.calls.find((c) => c.method === 'POST' && c.url === '/api/apollo/tasks');
        D.unmountDeck();
        delete globalThis.__pantheonLastPickedRoute;
        out({{ made: made.body }});
    """)
    assert o["made"]["model"] == GEMMA and o["made"]["endpoint_url"] == URL
    assert o["made"]["title"] == "Workstation prep-checks" and o["made"]["start"] is True


def test_run_again_sends_the_model_picked(board_box):
    o = _run(board_box, board_js._PREAMBLE, f"""
        globalThis.__pantheonLastPickedRoute = {{ model: '{GEMMA}', endpoint_url: '{URL}', session_id: '' }};
        const ASKING = {{ ...GOAL, state: 'needs_you', run: {{ status: 'none' }}, question: 'You stopped it. Run it again?' }};
        server.tasks = [ASKING];
        server.team = {{ ...SOLO, members: [{{ ...SOLO.members[0], state: 'needs_you' }}] }};
        D.mountDeck();
        await D.openGoal('g1');
        await settle();
        button(board(), 'Run again').click();
        await settle();
        const writes = log.calls.filter((c) => c.method !== 'GET').map((c) => [c.url, c.body || null]);
        D.unmountDeck();
        delete globalThis.__pantheonLastPickedRoute;
        out({{ writes }});
    """)
    assert o["writes"] == [["/api/apollo/tasks/g1/start", {"model": GEMMA, "endpoint_url": URL}]]


def test_escape_while_the_model_pick_is_loading_cancels_before_dispatch(box):
    o = _run(box, _PREAMBLE, """
        D.mountDeck();
        await settle();
        const deck = document.getElementById('apollo-deck');
        const show = deck.querySelector('.apo-newgoal-b');
        show.click();
        const form = deck.querySelector('.apo-newgoal');
        form.querySelector('.apo-input').value = GOAL.title;
        form.dispatchEvent({ type: 'submit', preventDefault() {} });
        form.dispatchEvent({ type: 'keydown', key: 'Escape', preventDefault() {}, stopPropagation() {} });
        show.click();
        await settle();
        out({ draft: form.querySelector('.apo-input').value === GOAL.title, open: !form.hidden,
              posts: log.calls.filter(c => c.method === 'POST').length });
        D.unmountDeck();
    """)
    assert o == {"draft": True, "open": True, "posts": 0}


def test_once_dispatched_a_late_goal_never_takes_over_a_new_selection_in_the_same_space(box):
    o = _run(box, _PREAMBLE, """
        server.tasks = [GOAL, ASK];
        D.mountDeck();
        await settle();
        const deck = document.getElementById('apollo-deck');
        deck.querySelector('.apo-newgoal-b').click();
        const form = deck.querySelector('.apo-newgoal');
        form.querySelector('.apo-input').value = GOAL.title;
        const fetch = globalThis.fetch;
        let finish;
        globalThis.fetch = (url, opts) => {
          if (url !== '/api/apollo/tasks' || opts.method !== 'POST') return fetch(url, opts);
          return new Promise(resolve => { finish = () => resolve({ ok: true, json: async () => GOAL }); });
        };
        form.dispatchEvent({ type: 'submit', preventDefault() {} });
        await settle();
        const hide = form.querySelectorAll('button').map(b => b.textContent);
        await D.openGoal(ASK.id);
        finish();
        await settle();
        out({ hide, current: D.openGoalId(), toast: log.toasts.some(t => t.startsWith('On it')) });
        D.unmountDeck();
    """)
    assert o == {"hide": ["Starting…", "Hide"], "current": "g2", "toast": False}


def test_a_late_goal_response_cannot_take_the_person_back_to_a_different_space(box):
    o = _run(box, _PREAMBLE, """
        D.mountDeck();
        await settle();
        const deck = document.getElementById('apollo-deck');
        const form = deck.querySelector('.apo-newgoal');
        const [title] = form.querySelectorAll('.apo-input');
        title.value = GOAL.title;
        const fetch = globalThis.fetch;
        let finish, posted;
        globalThis.fetch = async (url, opts) => {
          if (url !== '/api/apollo/tasks' || opts.method !== 'POST') return fetch(url, opts);
          posted = JSON.parse(opts.body);
          return new Promise(resolve => { finish = () => resolve({ ok: true, json: async () => GOAL }); });
        };
        form.dispatchEvent({ type: 'submit', preventDefault() {} });
        await settle();
        space.id = 'another-space';
        await D.refresh();
        finish();
        await settle();
        out({ posted: posted.space_id, board: !!deck.querySelector('.apo-board-h'), chats: log.chats,
              toast: log.toasts.some(t => t.startsWith('On it')) });
        D.unmountDeck();
    """)
    assert o == {"posted": "sp-work", "board": False, "chats": [], "toast": False}
