# SPDX-License-Identifier: AGPL-3.0-or-later
"""A step a stop cuts off is said to be maybe-done (`B2500`).

Before this, Pantheon stopping while an agent's tool ran (a crash, a power cut,
a container restart) left the chat ending at the person's message: the reply
was never saved, and the step that was running (a file half-written, a mail
that may have gone) was news to the person and the model alike.

What is pinned, through the real tool wrapper (`execute_tool_block`), the real
events table on a file sqlite, and the real start-up sweep:

  * a step that changes something writes `tool_intent` BEFORE it runs, and
    `tool_settled` after, however it ends (an error, a Stop);
  * a read writes neither, and a tool nobody classified counts as a change;
  * the rows hold the tool's name and the time, never its arguments;
  * at start-up, an intent a previous process left open becomes
    `tool_interrupted` under its own run, the run's receipt shows it, and its
    chat is told once, in a message naming the step;
  * a second start-up tells nobody again, and a step this process has open is
    never closed by the sweep;
  * `app.py` runs the sweep at start-up, before any turn.
"""
import asyncio
import json
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import core.database as core_db
from core.database import Base, Event
from src import events as ev
from src import step_ledger as sl
import src.tool_execution as te
from src.agent_tools import ToolBlock

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/steps.db", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    maker = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setattr(core_db, "SessionLocal", maker)
    ev._last_prune = 0.0
    yield maker
    engine.dispose()


def rows(maker, *kinds):
    s = maker()
    try:
        q = s.query(Event)
        if kinds:
            q = q.filter(Event.kind.in_(kinds))
        return [(e.kind, e.name, e.session_id, e.outcome, json.loads(e.detail) if e.detail else None, e.run_id)
                for e in q.order_by(Event.id.asc()).all()]
    finally:
        s.close()


def run(block, **kw):
    return asyncio.run(te.execute_tool_block(block, security_context=te.NO_TOOL_SECURITY_CONTEXT, **kw))


class Chats:
    """What `sweep_interrupted` needs of the session manager, and what it said."""

    def __init__(self, known):
        self.known = set(known)
        self.said = []
        self.saved = 0

    def get_session(self, sid):
        return object() if sid in self.known else None

    def add_message(self, sid, message):
        self.said.append((sid, message.role, message.content, message.metadata))

    def save_sessions(self):
        self.saved += 1


def test_what_counts_as_a_change():
    assert sl.changes_something("write_file")
    assert sl.changes_something("bash")
    assert sl.changes_something("a_tool_nobody_classified")
    assert not sl.changes_something("read_file")
    assert not sl.changes_something("web_search")


def test_a_changing_step_is_opened_before_it_runs_and_closed_after(db, monkeypatch):
    seen_while_running = []

    async def far_end(block, **kwargs):
        seen_while_running.extend(rows(db, sl.INTENT_KIND, sl.SETTLED_KIND))
        return "wrote", {"output": "ok", "exit_code": 0}

    monkeypatch.setattr(te, "_execute_tool_block_impl", far_end)
    run(ToolBlock("write_file", "notes/secret-plan.md\nthe contents nobody may keep"),
        session_id="chat-1", owner="alice")

    # Opened before the tool ran, and not yet closed then.
    assert [(k, n, s, o) for k, n, s, o, _, _ in seen_while_running] == [
        (sl.INTENT_KIND, "write_file", "chat-1", "open")]
    after = rows(db, sl.INTENT_KIND, sl.SETTLED_KIND)
    assert [(k, o) for k, _, _, o, _, _ in after] == [(sl.INTENT_KIND, "open"), (sl.SETTLED_KIND, "ok")]
    assert after[0][4]["intent"] == after[1][4]["intent"]
    # Nothing of the call's content is kept.
    stored = json.dumps(after)
    assert "secret-plan" not in stored and "contents nobody" not in stored


def test_a_read_writes_no_step_rows(db, monkeypatch):
    async def far_end(block, **kwargs):
        return "read", {"output": "text", "exit_code": 0}

    monkeypatch.setattr(te, "_execute_tool_block_impl", far_end)
    run(ToolBlock("read_file", "a.txt"), session_id="chat-1", owner="alice")
    assert rows(db, sl.INTENT_KIND, sl.SETTLED_KIND) == []


def test_a_failed_or_stopped_step_is_still_closed(db, monkeypatch):
    async def fails(block, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(te, "_execute_tool_block_impl", fails)
    with pytest.raises(RuntimeError):
        run(ToolBlock("write_file", "a.txt\nx"), session_id="chat-1", owner="alice")

    async def stopped(block, **kwargs):
        raise asyncio.CancelledError()

    monkeypatch.setattr(te, "_execute_tool_block_impl", stopped)
    with pytest.raises(asyncio.CancelledError):
        run(ToolBlock("bash", "sleep 100"), session_id="chat-1", owner="alice")

    settled = [(n, o) for k, n, _, o, _, _ in rows(db, sl.SETTLED_KIND)]
    assert settled == [("write_file", "exception"), ("bash", "cancelled")]
    # A step closed in this process is nothing for the next start-up to say.
    chats = Chats({"chat-1"})
    assert sl.sweep_interrupted(chats)["closed"] == 0
    assert chats.said == []


def _left_open_by_an_earlier_process(tool, chat, run_id):
    """What a crash leaves: an intent written by another process, never settled."""
    this_process = sl.BOOT_ID
    sl.BOOT_ID = "an-earlier-process"
    token = ev._run_id.set(run_id)
    try:
        assert sl.begin(tool, session_id=chat, owner="alice")
    finally:
        ev._run_id.reset(token)
        sl.BOOT_ID = this_process


def test_a_step_left_open_by_a_stop_is_closed_and_its_chat_told_once(db):
    _left_open_by_an_earlier_process("write_file", "chat-1", "run-a")
    _left_open_by_an_earlier_process("send_email", "chat-1", "run-a")
    _left_open_by_an_earlier_process("bash", "chat-gone", "run-b")
    # And one this process has open right now, which must stay open.
    mine = sl.begin("write_file", session_id="chat-2", owner="alice")
    assert mine

    chats = Chats({"chat-1"})
    done = sl.sweep_interrupted(chats)
    assert done == {"closed": 3, "chats_told": 1}

    interrupted = rows(db, sl.INTERRUPTED_KIND)
    assert sorted((n, s, o, r) for _, n, s, o, _, r in interrupted) == [
        ("bash", "chat-gone", "interrupted", "run-b"),
        ("send_email", "chat-1", "interrupted", "run-a"),
        ("write_file", "chat-1", "interrupted", "run-a"),
    ]
    assert mine not in {d["intent"] for _, _, _, _, d, _ in interrupted}

    # The chat is told, in one message that names both steps.
    [(chat, role, text, meta)] = chats.said
    assert chat == "chat-1" and role == "assistant"
    assert "`write_file`" in text and "`send_email`" in text
    assert "may have finished, partly finished, or not run at all" in text
    assert [s["tool"] for s in meta[sl.NOTE_KEY]] == ["write_file", "send_email"]
    assert chats.saved == 1

    # The run's receipt shows what was cut off.
    assert [i["name"] for i in ev.receipt("run-a")["interrupted"]] == ["write_file", "send_email"]

    # A second start-up says nothing again.
    again = Chats({"chat-1"})
    assert sl.sweep_interrupted(again) == {"closed": 0, "chats_told": 0}
    assert again.said == []


def test_the_note_reads_as_a_sentence():
    one = sl.note_text([{"tool": "write_file", "started": None}])
    assert one.startswith("Pantheon stopped while a step was still running: `write_file`")
    two = sl.note_text([{"tool": "a", "started": None}, {"tool": "b", "started": None}])
    assert "these steps were still running: `a`" in two


def test_the_app_sweeps_at_start_up_and_the_wrapper_opens_and_closes():
    app = (ROOT / "app.py").read_text()
    start = app.index("async def _startup_event")
    end = app.index("async def _shutdown_event")
    assert "sweep_interrupted" in app[start:end]
    wrapper = (ROOT / "src/tool_execution.py").read_text()
    body = wrapper[wrapper.index("async def execute_tool_block("):wrapper.index("async def _execute_tool_block_impl(")]
    assert body.count("step_ledger.begin(") == 1 and body.count("step_ledger.settle(") == 1
