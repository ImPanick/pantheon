# SPDX-License-Identifier: AGPL-3.0-or-later
"""A message reads and writes its own person's memories, not everybody's.

Everyone's memories are one file. Each message parsed all of it six times and
spelled all of it out twice, one message at a time, so every person who joined
made everybody else's first word later: `scripts/load_suite.py` found it at the
top of what a busy server did. The file, and what every call answers, are as
they were; it is parsed once each time it is written, and a write spells out the
records that changed.
"""
import json
import threading

import pytest

from src import memory as M


def _file(store):
    with open(store.memory_file, encoding="utf-8") as f:
        return f.read()


@pytest.fixture
def store(tmp_path):
    manager = M.MemoryManager(str(tmp_path))
    entries = []
    for who in ("ana", "ben", "eve"):
        for n in range(20):
            entries.append(manager.add_entry(f"{who} likes “{n}”\nand more", owner=who))
    manager.save(entries)
    return manager


@pytest.fixture
def work(monkeypatch):
    """How many records were parsed from the file and how many were spelled out."""
    done = {"parsed": 0, "spelled": 0}
    validate, spell = M.MemoryManager._validate_entries, json.dumps

    def counted(self, entries):
        done["parsed"] += len(entries)
        return validate(self, entries)

    def dumps(value, *args, **kwargs):
        done["spelled"] += len(value) if isinstance(value, list) else 1
        return spell(value, *args, **kwargs)
    monkeypatch.setattr(M.MemoryManager, "_validate_entries", counted)
    monkeypatch.setattr(M.json, "dumps", dumps)
    return done


def _a_message(manager, who):
    mine = manager.load(owner=who)
    manager.style_profile(owner=who)
    manager.record_style_observation("why do tides come twice a day", owner=who)
    manager.increment_uses([mine[0]["id"], mine[1]["id"]])


def test_a_message_touches_only_what_it_changes(store, work):
    _a_message(store, "ana")
    work.update(parsed=0, spelled=0)
    _a_message(store, "ben")
    assert work["parsed"] <= 2 and work["spelled"] <= 8, work


def test_the_file_is_laid_out_as_it_always_was(store):
    _a_message(store, "ana")
    assert _file(store) == json.dumps(json.loads(_file(store)), ensure_ascii=False, indent=2)
    store.save([])
    assert _file(store) == "[]"
    assert store.load(owner="ana") == [] and store.load() == []


def test_what_a_message_wrote_is_there_for_a_fresh_reader(store, tmp_path):
    _a_message(store, "ana")
    M._KEPT.clear()
    fresh = M.MemoryManager(str(tmp_path))
    mine = fresh.load(owner="ana")
    assert [m["uses"] for m in mine[:3]] == [1, 1, 0] and mine[0]["last_used"]
    assert fresh.style_profile(owner="ana")["style"]["messages"] == 1
    assert len(fresh.load(owner="ben")) == 20


def test_what_somebody_else_wrote_is_read(store):
    store.load(owner="ana")
    entries = json.loads(_file(store))
    entries[0]["text"] = "changed by another process"
    with open(store.memory_file, "w", encoding="utf-8") as f:
        json.dump([*entries, {"text": "added by hand", "owner": "ana"}], f)
    texts = [m["text"] for m in store.load(owner="ana")]
    assert texts[0] == "changed by another process" and texts[-1] == "added by hand"
    assert store.load(owner="ana")[-1]["status"] == "committed", "what a record left out is filled in"
    store.increment_uses([store.load(owner="ana")[0]["id"]])
    assert store.load(owner="ana")[0]["text"] == "changed by another process"


def test_a_caller_changes_its_own_copy(store):
    mine = store.load(owner="ana")
    mine[0]["text"] = "scribbled"
    mine[0]["edges"].append({"to": "x"})
    profile = store.record_style_observation("a note", owner="ana")
    profile["style"]["messages"] = 99
    assert store.load(owner="ana")[0]["text"].startswith("ana likes")
    assert store.load(owner="ana")[0]["edges"] == []
    assert store.style_profile(owner="ana")["style"]["messages"] == 1
    saved = store.load_all_for_update()
    store.save(saved)
    saved[0]["text"] = "after the save"
    assert store.load(owner="ana")[0]["text"].startswith("ana likes")


def test_messages_at_once_all_count(store):
    ids = {who: store.load(owner=who)[0]["id"] for who in ("ana", "ben", "eve")}

    def talk(who):
        for _ in range(10):
            store.record_style_observation("and what about the moon", owner=who)
            store.increment_uses([ids[who]])
            entries = store.load_all_for_update()
            entries.append(store.add_entry(f"{who} said so", owner=who))
            store.save(entries)
    threads = [threading.Thread(target=talk, args=(who,)) for who in ids]
    [t.start() for t in threads]
    [t.join() for t in threads]
    M._KEPT.clear()
    for who, first in ids.items():
        mine = store.load(owner=who)
        assert next(m for m in mine if m["id"] == first)["uses"] == 10
        assert sum(m["text"] == f"{who} said so" for m in mine) == 10
        assert store.style_profile(owner=who)["style"]["messages"] == 10


def test_a_store_that_cannot_be_read_is_never_written_over(store):
    store.load(owner="ana")
    with open(store.memory_file, "w", encoding="utf-8") as f:
        f.write('[{"text": "cut sh')
    assert store.load(owner="ana") == [] and store.style_profile(owner="ana") is None
    assert store.record_style_observation("hello there", owner="ana") is None
    store.increment_uses(["x"])
    assert _file(store) == '[{"text": "cut sh'
