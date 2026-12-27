# SPDX-License-Identifier: AGPL-3.0-or-later
"""A skill's counts are one file for everyone, and its history is in the
database. The history row is written after the file is let go, so a busy
database never holds up someone else's skill."""
import threading

import pytest

from services.memory import skills as S


@pytest.mark.parametrize("change", [
    lambda m: m.record_use("tidy", owner="ada"),
    lambda m: m.set_audit("tidy", "pass", owner="ada"),
])
def test_someone_elses_skill_is_counted_while_the_row_is_written(tmp_path, monkeypatch, change):
    manager, counted = S.SkillsManager(str(tmp_path), library_root=""), []

    def event(name, what, **kw):
        other = threading.Thread(target=manager.record_open, args=("theirs",), kwargs={"owner": "bo"})
        other.start()
        other.join(2)
        counted.append(not other.is_alive())
    monkeypatch.setattr(S, "_skill_event", event)
    change(manager)
    assert counted == [True]
    assert manager._load_usage().keys() == {"ada::tidy", "bo::theirs"}
