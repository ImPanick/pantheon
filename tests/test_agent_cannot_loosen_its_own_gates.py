# SPDX-License-Identifier: AGPL-3.0-or-later
"""B42 — the agent could take off the gates that exist to constrain it.

Found while working `H18`, whose framing was "twelve settings the model can
change and a person cannot" and whose own text says `agent_email_confirm` "is
the one that matters". It matters more than that: the row read it as a missing
control, and the missing control is the smaller half.

Measured before anything was written, by the stored value rather than the exit
code (these refusals answer `exit_code: 0` with a message, so an exit code
proves nothing):

    manage_settings set agent_email_confirm false   True -> False

It took effect. The agent could remove the gate requiring a person to approve an
email before it sends — through a tool call that looks identical whether the
instruction came from the operator or from a page the agent was told to read.

`agent_loop.py` already argues this for role profiles: a profile "may only raise
strictness — a profile that lowers the rung hands a user a way to switch their
own confirmation gate off." The same sentence applies with more force to the
agent itself.

**`trust_rung` was in the first version of this and has been removed, and the
removal is the more interesting half.** The measurement was real —
`gate_on_untrusted -> allow_listed` took effect — but calling it "lowering the
ladder" was wrong: `allow_listed` is one of `_RUNGS_THAT_ASK_UNTAINTED`, so it
asks in clean runs that the default lets through. The rungs are not a ladder
that can be read from outside; `decision_for` carries the reproduction showing
"the two stricter rungs were strictly less protected than the one they sit
below". And `test_the_chat_tool_still_sets_a_rung_it_does_implement` sets the
strictest rung from chat on purpose. A refusal here would have been a security
change resting on an ordering the codebase says does not hold. `P7-13`.
"""
import asyncio
import importlib
import json
import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
INDEX = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
SETTINGS_JS = (ROOT / "static" / "js" / "settings.js").read_text(encoding="utf-8")


@pytest.fixture
def agent(tmp_path, monkeypatch):
    """`manage_settings` against a data dir of our own, plus a reader."""
    monkeypatch.setenv("PANTHEON_DATA_DIR", str(tmp_path))
    import src.constants, src.settings as S
    importlib.reload(src.constants)
    importlib.reload(S)
    from src.agent_tools.admin_tools import do_manage_settings

    def call(**args):
        result = asyncio.run(do_manage_settings(json.dumps(args)))
        S._invalidate_caches()
        return result

    yield call, S
    monkeypatch.delenv("PANTHEON_DATA_DIR", raising=False)
    importlib.reload(src.constants)
    importlib.reload(S)


GATES = [
    ("agent_email_confirm", False, "the human-approval gate on sending email"),
    ("agent_verifier_subagent", True, "the check on its own claims"),
    # `P12-10` declared `approval_timeout_seconds`, and declaring a key hands it
    # to the agent as well as to the person — `DEFAULT_SETTINGS` is the
    # allowlist for both. A longer deadline is a card that stays answerable
    # instead of closing as denied; a shorter one moves the operator's gate
    # without them. Either direction is the agent editing the clock on the
    # question it is being asked.
    ("approval_timeout_seconds", 86_400,
     "the deadline after which an unanswered approval is denied"),
]


@pytest.mark.parametrize("key,value,what", GATES, ids=[g[0] for g in GATES])
def test_the_agent_cannot_set_it(agent, key, value, what):
    """Asserted on the STORED VALUE. The first version of this measurement read
    `exit_code`, which is 0 for a refusal, and reported three gates as writable
    that were not — and two that were, as if they were the same kind of thing."""
    call, S = agent
    before = S.get_setting(key)
    assert before != value, f"precondition: {key} would have to change to prove anything"
    call(action="set", key=key, value=value)
    assert S.get_setting(key) == before, f"the agent changed {what}"


@pytest.mark.parametrize("key,value,what", GATES, ids=[g[0] for g in GATES])
def test_the_agent_cannot_reset_it_either(agent, key, value, what):
    """`reset` writes the shipped default, which for all three is the SAFE
    direction today — so this refusal is not protecting anything right now. It
    is refused anyway, because "the agent may only move this in the safe
    direction" inverts the day someone changes a default, and a control the
    agent cannot touch is easier to reason about than one it touches
    carefully."""
    call, S = agent
    call(action="set", key=key, value=value)   # blocked, but establishes intent
    result = call(action="reset", key=key)
    assert "Settings" in str(result.get("response", "")), \
        f"reset of {key} did not refuse and point somewhere"


def test_the_refusal_says_where_to_go_instead(agent):
    """A refusal with no destination is one the person works around."""
    call, _ = agent
    response = str(call(action="set", key="agent_email_confirm", value=False).get("response", ""))
    assert "agent_email_confirm" in response, "name the setting"
    assert "Settings" in response, "name where it can be changed"
    assert "including if you ask me to" in response, \
        "the refusal must survive being asked politely, and say so"


def test_the_agent_can_still_read_them(agent):
    """Read-only, not invisible. The agent should be able to say "email is held
    for approval" when asked why a message has not gone out."""
    call, _ = agent
    result = call(action="get", key="agent_email_confirm")
    assert "True" in str(result.get("response", "")) or result.get("value") is not None


def test_ordinary_settings_are_untouched(agent):
    """The restriction has to be narrow or it stops being kept.

    `P7-12` changed the value this used: it set the step cap to 42, a *raise*
    from 20, and `D-2026-09-08-04`'s non-negotiable failsafe is that a raise the
    agent grants itself is scoped to its run and *never becomes the stored
    default* — `tests/test_the_agent_raises_its_own_limits_for_the_run.py`
    pins that. What this test is for is unchanged: `B42`'s refusal does not
    reach the loop caps, so a write of one is still saved — shown with a
    lowering, which is saved exactly as before."""
    call, S = agent
    call(action="set", key="agent_max_rounds", value=12)
    assert S.get_setting("agent_max_rounds") == 12


def test_the_loop_caps_are_deliberately_not_in_the_set(agent):
    """`agent_max_rounds` and `agent_max_tool_calls` are runaway and cost caps
    with no approval semantics, and "give yourself more steps" is a real thing
    to ask for. Filed as `P7-12` rather than swept in — a restriction that has
    to be argued each time is one nobody keeps.

    `B554`: asked of the SET, not of its source text. This split the file on
    `_SELF_RESTRAINT_KEYS = {` and searched the block, which is code and prose
    interleaved — so a comment inside the set naming a cap failed it, and a
    cap really added to the set under another spelling could pass it. The set
    is at module scope now; membership is the question."""
    from src.agent_tools import admin_tools
    assert "agent_max_rounds" not in admin_tools._SELF_RESTRAINT_KEYS
    assert "agent_max_tool_calls" not in admin_tools._SELF_RESTRAINT_KEYS
    # And the refusal agrees with the set: a cap is written, not refused.
    call, S = agent
    call(action="set", key="agent_max_tool_calls", value=7)
    assert S.get_setting("agent_max_tool_calls") == 7
    source = pathlib.Path(admin_tools.__file__).read_text(encoding="utf-8")
    assert "P7-12" in source, "the deliberate omission must point at where it is argued"


# ── `B553`: a refusal names a surface that can set the key it refused ──

def _ids_and_labels(html_text):
    """`{element id: its label text}` from the markup, parsed rather than
    searched: a `<label for=…>` or the element named by `aria-labelledby`."""
    from html.parser import HTMLParser

    class _P(HTMLParser):
        def __init__(self):
            super().__init__()
            self.ids, self.label_for, self.by_id_text = set(), {}, {}
            self.labelledby = {}
            self._open = []          # (tag, for_or_id, text parts)

        def handle_starttag(self, tag, attrs):
            a = dict(attrs)
            if a.get("id"):
                self.ids.add(a["id"])
                if a.get("aria-labelledby"):
                    self.labelledby[a["id"]] = a["aria-labelledby"].split()
            if tag == "label" and a.get("for"):
                self._open.append(("for", a["for"], []))
            elif a.get("id") and tag in ("div", "span"):
                self._open.append(("id", a["id"], []))
            else:
                self._open.append(None)

        def handle_endtag(self, tag):
            while self._open:
                top = self._open.pop()
                if top is None:
                    return
                kind, key, parts = top
                text = " ".join("".join(parts).split())
                (self.label_for if kind == "for" else self.by_id_text)[key] = text
                return

        def handle_data(self, data):
            for entry in self._open:
                if entry is not None:
                    entry[2].append(data)

    parser = _P()
    parser.feed(html_text)
    labels = dict(parser.label_for)
    for element_id, label_ids in parser.labelledby.items():
        labels.setdefault(element_id, " ".join(parser.by_id_text.get(i, "") for i in label_ids))
    return parser.ids, labels


def _scripts_naming(element_id):
    js = ROOT / "static" / "js"
    return [f for f in js.rglob("*.js")
            if element_id in f.read_text(encoding="utf-8")]


def test_every_self_restraint_key_has_a_named_surface():
    from src.agent_tools import admin_tools
    assert set(admin_tools._SELF_RESTRAINT_WHERE) == set(admin_tools._SELF_RESTRAINT_KEYS)


def _self_restraint_keys():
    from src.agent_tools import admin_tools
    return sorted(admin_tools._SELF_RESTRAINT_KEYS)


# A value the admin's door accepts, for each key Settings has no control for.
_DIRECT_VALUES = {
    "approval_timeout_seconds": 900,
    "workflow_approval_timeout_seconds": 3600,
    "api_token_max_days": 180,
    "workstation_backend": "container",
    "auth_login_rate_limit": 20,
    "auth_login_rate_window_seconds": 120,
    "auth_signup_rate_limit": 5,
    "auth_signup_rate_window_seconds": 600,
    "auth_setup_rate_limit": 5,
    "auth_setup_rate_window_seconds": 600,
}


@pytest.mark.parametrize("key", _self_restraint_keys())
def test_the_refusal_names_a_surface_that_can_actually_set_it(agent, monkeypatch, key):
    """`B553`'s `Verify:`, for every key in `_SELF_RESTRAINT_KEYS`. Where the
    refusal names a Settings control, the control is in the page under that
    label and a script that saves the key drives it; where it names
    `POST /api/auth/settings`, that route is called as an admin and stores it."""
    from src.agent_tools import admin_tools

    call, S = agent
    for action in ("set", "reset"):
        response = str(call(action=action, key=key, value=1).get("response", ""))
        assert admin_tools.self_restraint_where(key) in response, (action, response)
        assert "Open Settings and change it there" not in response

    where = admin_tools._SELF_RESTRAINT_WHERE[key]
    if where is not None:
        section, label, element_id = where
        ids, labels = _ids_and_labels(INDEX)
        assert element_id in ids, f"{key}: no #{element_id} in static/index.html"
        assert labels.get(element_id) == label, (key, labels.get(element_id))
        assert any(key in f.read_text(encoding="utf-8") for f in _scripts_naming(element_id)), \
            f"{key}: no script that drives #{element_id} saves {key}"
    else:
        assert "POST /api/auth/settings" in admin_tools.self_restraint_where(key)
        from test_both_doors_hold_a_setting_to_one_range import _route_post

        store = dict(S.DEFAULT_SETTINGS)
        _route_post(monkeypatch, store)({key: _DIRECT_VALUES[key]})
        assert store[key] == _DIRECT_VALUES[key], (key, store[key])


# ── the other half of the trade ──

def test_the_person_can_reach_the_email_gate(agent):
    """Taking the setting away from the agent is only a trade if the person has
    it. Before this, `agent_email_confirm` had zero references under `static/`
    except comments about it."""
    assert 'id="set-emailConfirm"' in INDEX
    assert "initEmailConfirm();" in SETTINGS_JS
    assert "agent_email_confirm: !!input.checked" in SETTINGS_JS


def test_a_stored_false_is_not_read_as_missing():
    """The worst direction for this control to be wrong in: showing the gate as
    on while mail goes out unapproved."""
    body = SETTINGS_JS.split("async function initEmailConfirm(", 1)[1].split("\n}", 1)[0]
    assert "settings.agent_email_confirm !== undefined" in body


def test_a_failed_save_puts_the_switch_back():
    """A control that looks changed and did not save is worse here than one
    that visibly refused."""
    body = SETTINGS_JS.split("async function initEmailConfirm(", 1)[1].split("\n}", 1)[0]
    assert "input.checked = !input.checked;" in body
    assert "Left unchanged" in body


def test_the_panel_says_the_agent_cannot_turn_it_off():
    """Otherwise the first thing anyone does is ask the agent to.

    Whitespace-normalised: prose in HTML wraps, and the first version of this
    test failed on a sentence that was present and merely had a line break in
    the middle of it. `Law 20`'s point about matching text rather than meaning,
    in its mildest form."""
    import re as _re
    card = _re.sub(r"\s+", " ", INDEX.split('id="set-emailConfirm"', 1)[1][:900])
    # `COPY-U-38` (P23-03): one line, the same promise (Doc 2 § 5).
    assert "The agent can't switch it off, even if asked in chat." in card


def test_the_trust_ladder_already_had_a_control():
    """Checked rather than assumed: if `trust_rung` had no UI either, `B42`
    would be a lockout rather than a trade. It has one — and in the end
    `trust_rung` was left writable from chat anyway, so this stands as the
    check that a person can reach it either way."""
    ladder = ROOT / "static" / "js" / "trustLadder.js"
    assert ladder.exists()
    assert "trust_rung" in ladder.read_text(encoding="utf-8")


def test_the_trust_rung_is_deliberately_still_writable(agent):
    """The correction, pinned so it is not quietly undone.

    A future reader looking at `agent_email_confirm` will reasonably ask why the
    confirmation ladder is not beside it. The answer is that no strictness order
    exists to judge a write against, and `P7-13` is where that is argued."""
    call, S = agent
    call(action="set", key="trust_rung", value="ask_every_time")
    assert S.get_setting("trust_rung") == "ask_every_time", \
        "a person asking for MORE confirmation from chat must still work"
    from src.agent_tools import admin_tools
    source = pathlib.Path(admin_tools.__file__).read_text(encoding="utf-8")
    assert "P7-13" in source, "the omission must point at where it is argued"
