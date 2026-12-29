# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where the approval rows of one week meet.

`B2950` asks before anything is deleted, in a chat that has read nothing too.
`B3044` asks before a switched-off tool is used. A deletion through a tool that
is off meets both: one card that says both, and a yes to it is not a yes to the
next deletion.

`B3010` passes a message on to Apollo without the cards that wait there being
dropped; `B3040` takes back what was given with a card that is. A card that was
kept keeps what was given with it.
"""
import time

import pytest

from src import access_asks, tool_approvals
from src.tool_approvals import ToolApprovalStore

from test_a_switched_off_tool_asks_when_a_job_needs_it import _run, _yes
from test_the_assistant_cannot_give_itself_more_reach import _cards


def _delete(path):
    return f"```bash\nrm -rf {path}\n```"


def test_a_deletion_with_shell_off_is_one_card_that_says_both(monkeypatch, tmp_path):
    one, two = tmp_path / "one", tmp_path / "two"
    one.mkdir(), two.mkdir()
    events, ran = _run(monkeypatch, tmp_path, [_delete(one), "Done."])
    card, = _cards(events)
    assert not ran and one.exists()
    assert card["asks_for"] == "switch" and "Shell is off" in card["question"]
    assert "Your Shell switch stays as you set it" in card["description"]
    assert "delet" in card["description"], card["description"]

    events, ran = _run(monkeypatch, tmp_path, [_delete(two), "Done."], grant=_yes(card))
    assert not one.exists(), "the yes covers what it showed"
    assert two.exists() and len(_cards(events)) == 1, "and not the next deletion"
    assert _cards(events)[0].get("asks_for") is None, "Shell itself isn't asked about twice"


@pytest.mark.parametrize("keep", [True, False])
def test_a_card_that_stays_keeps_what_was_given_with_it(monkeypatch, keep):
    ended = []
    monkeypatch.setattr(access_asks, "ended_without_a_yes", ended.append)
    store = ToolApprovalStore()
    pending = store.create(
        owner="alice", session_id="apollo", origin_run_id="r", tool_name="bash", content="rm -rf build",
        workspace=None, external_untrusted_context_seen=True, selected_tools=("bash",),
        continuation_query="clean up", capabilities=tool_approvals.capabilities_for_action("bash", "rm -rf build"))
    object.__setattr__(pending, "shown", {"asks": [{"kind": "root"}]})
    assert store.retire_for_session(owner="alice", session_id="apollo", keep=keep) is True, "what it had read counts either way"
    assert ended == ([] if keep else [pending.approval_id])
    assert (pending.approval_id in store._pending) is keep
