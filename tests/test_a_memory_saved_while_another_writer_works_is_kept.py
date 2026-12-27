# SPDX-License-Identifier: AGPL-3.0-or-later
"""Everybody's memories are one file with many writers: a chat turn's counters,
a worker thread, the Brain's MCP server in its own process, and a tidy that
waits minutes for a model. Each writes its own change and leaves the others'."""
import asyncio
import json
import multiprocessing
import threading

import pytest

from src.memory import MemoryManager, MemoryStoreUnreadable


def add(manager, text, owner="ada"):
    entries = manager.load_all_for_update()
    entry = manager.add_entry(text, owner=owner)
    entries.append(entry)
    manager.save(entries)
    return entry


def texts(manager, owner=None):
    return {e["text"] for e in manager.load(owner=owner)}


def test_a_memory_added_since_another_writer_read_is_kept(tmp_path):
    mm = MemoryManager(str(tmp_path))
    mine = mm.load_all_for_update()
    mine.append(mm.add_entry("likes tea", owner="ada"))
    add(mm, "likes coffee", owner="bo")
    mm.save(mine)
    assert texts(mm) == {"likes tea", "likes coffee"}


def test_two_fields_of_one_memory_changed_at_once_are_both_kept(tmp_path):
    mm = MemoryManager(str(tmp_path))
    mid = add(mm, "lives in Bergen")["id"]
    mine, theirs = mm.load_all_for_update(), mm.load_all_for_update()
    mine[0]["text"] = "lives in Oslo"
    theirs[0]["pinned"] = True
    mm.save(theirs)
    mm.save(mine)
    [entry] = mm.load_all()
    assert (entry["id"], entry["text"], entry["pinned"]) == (mid, "lives in Oslo", True)


def test_a_deleted_memory_does_not_come_back(tmp_path):
    mm = MemoryManager(str(tmp_path))
    mid = add(mm, "an old address")["id"]
    add(mm, "a job")
    counting = mm.load_all_for_update()
    counting[0]["uses"] = 9
    deleting = mm.load_all_for_update()
    deleting[:] = [e for e in deleting if e["id"] != mid]
    mm.save(deleting)
    mm.save(counting)
    assert texts(mm) == {"a job"}


def test_a_store_that_cannot_be_read_is_not_written(tmp_path):
    mm = MemoryManager(str(tmp_path))
    add(mm, "a job")
    entries = mm.load_all_for_update()
    (tmp_path / "memory.json").write_text('[{"id": "x", ', encoding="utf-8")
    entries.append(mm.add_entry("new"))
    with pytest.raises(MemoryStoreUnreadable):
        mm.save(entries)
    assert (tmp_path / "memory.json").read_text(encoding="utf-8") == '[{"id": "x", '


def test_records_with_no_id_are_not_doubled(tmp_path):
    path = tmp_path / "memory.json"
    path.write_text(json.dumps([{"text": "one"}, {"text": "two"}]), encoding="utf-8")
    mm = MemoryManager(str(tmp_path))
    mine = mm.load_all_for_update()
    path.write_text(json.dumps([{"text": "one"}, {"text": "two"}, {"text": "three"}]), encoding="utf-8")
    mine.append(mm.add_entry("four"))
    mm.save(mine)
    assert sorted(e["text"] for e in mm.load_all()) == ["four", "one", "three", "two"]


def _add_some(data_dir, who, start):
    mm = MemoryManager(data_dir)
    start.wait()
    for n in range(8):
        add(mm, f"{who} {n}", owner=who)


def test_processes_and_threads_each_keep_what_they_add(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    start = ctx.Event()
    mm = MemoryManager(str(tmp_path))
    seen = add(mm, "counted", owner="ada")["id"]
    others = [ctx.Process(target=_add_some, args=(str(tmp_path), f"p{i}", start)) for i in range(2)]
    [p.start() for p in others]
    here = [threading.Thread(target=_add_some, args=(str(tmp_path), f"t{i}", start)) for i in range(2)]
    here += [threading.Thread(target=lambda: (start.wait(), [mm.increment_uses([seen]) for _ in range(8)]))
             for _ in range(2)]
    [t.start() for t in here]
    start.set()
    [w.join(60) for w in others + here]
    assert len(mm.load_all()) == 1 + 4 * 8
    assert next(e for e in mm.load_all() if e["id"] == seen)["uses"] == 16
    assert not list(tmp_path.glob("*.tmp*"))


def test_a_tidy_keeps_what_was_said_while_the_model_read(tmp_path, monkeypatch):
    import src.llm_core as llm_core
    from services.memory import memory_extractor

    mm = MemoryManager(str(tmp_path))
    kept, edited, merged = (add(mm, t)["id"] for t in ("likes tea", "works in Bergen", "likes tea a lot"))
    gone = add(mm, "owns a red bicycle")["id"]
    add(mm, "somebody else's", owner="bo")

    async def reads_for_a_while(*args, **kwargs):
        add(mm, "has a new dog")
        now = mm.load_all_for_update()
        next(e for e in now if e["id"] == edited)["text"] = "works in Oslo"
        now[:] = [e for e in now if e["id"] != gone]
        mm.save(now)
        return json.dumps([{"id": kept, "text": "likes tea", "merged_from": [merged]},
                           {"id": edited, "text": "Works in Bergen."},
                           {"id": gone, "text": "Owns a red bicycle."}])

    monkeypatch.setattr(llm_core, "llm_call_async", reads_for_a_while)
    out = asyncio.run(memory_extractor.audit_memories(mm, None, "http://x", "m", owner="ada"))
    assert "error" not in out
    live = {e["id"]: e["text"] for e in mm.load("ada") if not e.get("superseded_by")}
    assert "has a new dog" in live.values()
    assert live[edited] == "works in Oslo"
    assert gone not in live
    assert texts(mm, "bo") == {"somebody else's"}


def test_a_remember_command_never_writes_over_a_store_it_could_not_read(tmp_path):
    from src.chat_handler import ChatHandler

    damaged = '[{"id": "x", "text": "kept'
    (tmp_path / "memory.json").write_text(damaged, encoding="utf-8")
    handler = ChatHandler.__new__(ChatHandler)
    handler.memory_manager = MemoryManager(str(tmp_path))
    said = asyncio.run(handler.handle_memory_command(object(), "remember: buy milk"))
    assert "nothing was saved" in said
    assert (tmp_path / "memory.json").read_text(encoding="utf-8") == damaged


def test_what_a_person_asks_to_be_remembered_is_theirs_and_nobody_elses(tmp_path):
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    from src.chat_handler import ChatHandler

    mm = MemoryManager(str(tmp_path))
    add(mm, "is allergic to nuts", owner="bo")
    handler = ChatHandler.__new__(ChatHandler)
    handler.memory_manager, handler.session_manager = mm, MagicMock()
    ada = SimpleNamespace(id="s", owner="ada", add_message=lambda m: None)
    for _ in range(2):      # asked twice, kept once
        asyncio.run(handler.handle_memory_command(ada, "remember: is allergic to nuts"))
    assert [e["text"] for e in mm.load("ada")] == ["is allergic to nuts"]
    assert len(mm.load("bo")) == 1 and len(mm.load()) == 2
