# SPDX-License-Identifier: AGPL-3.0-or-later
"""A person's own skills are picked out before anything is copied.

`SkillsManager.load(owner)` copied every skill of everyone and the whole
bundled library, then kept the few that are the person's; the skills list, the
`/` menu and each turn in Agent mode ask it. What it answers is unchanged.
"""
import json

import pytest

from services.memory import skills as S


@pytest.fixture
def store(tmp_path):
    def write(root, name, owner):
        folder = root / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: about {name}\n" + (f"owner: {owner}\n" if owner else "")
            + "---\n\n## Procedure\n\n1. Do it\n", encoding="utf-8")
    library = tmp_path / "library" / "skills"
    for name in ("shipped-one", "shipped-two"):
        write(library, name, "")
    manager = S.SkillsManager(str(tmp_path / "data"), library_root=str(library))
    for name, owner in (("knots", "ana"), ("bread", "ana"), ("tides", "ben"), ("loose", "")):
        write(tmp_path / "data" / "skills", name, owner)
    rows = [{"title": "Shipped one", "owner": "ana"}, {"title": "Tides", "owner": "ana"},
            {"title": "Old notes", "owner": "ana"}, {"title": "Bens", "owner": "ben"}]
    (tmp_path / "data" / "skills.json").write_text(json.dumps(rows), encoding="utf-8")
    assert manager.legacy_file == str(tmp_path / "data" / "skills.json")
    return manager


@pytest.mark.parametrize("who, own", [("ana", {"knots", "bread", "old-notes"}), ("ben", {"tides", "bens"}), ("eve", set())])
def test_a_person_gets_the_same_skills_as_before(store, who, own):
    assert store.load(owner=who) == [s for s in store.load_all() if s.get("owner") == who]
    assert {s["name"] for s in store.load(owner=who)} == own


def test_nothing_but_their_own_is_copied(store, monkeypatch):
    S.os.remove(store.legacy_file)
    copied, copy = [], S._copy_skill_dict
    monkeypatch.setattr(S, "_copy_skill_dict", lambda d: copied.append(d["name"]) or copy(d))
    store.load(owner="ana")
    assert sorted(copied) == ["bread", "knots"]


def test_what_is_handed_out_is_the_callers_to_change(store):
    for listed in (store.load(owner="ana"), store.load_visible(owner="ana")):
        for skill in listed:
            skill["tags"].append("mine")
            skill["description"] = "changed"
    assert not [s for s in store.load_visible(owner="ana") if "mine" in s["tags"] or s["description"] == "changed"]
