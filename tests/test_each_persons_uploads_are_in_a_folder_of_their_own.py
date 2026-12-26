# SPDX-License-Identifier: AGPL-3.0-or-later
"""A person's knowledge uploads are in a folder that is theirs alone.

The folder was named by the safe form of the username, and two names can have
the same one: `ann lee` and `ann_lee`, or any two names with no ASCII in them.
A name that isn't its own safe form has a folder of its own now. Files already
in a folder two names lead to stay where they are and stay readable; erasing or
renaming one of the two touches only the files known to be theirs, and what
nothing tells apart is left and said.
"""
from __future__ import annotations

import os
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_the_knowledge_index_refills_itself import install  # noqa: F401 — the fixture
from tests.test_a_refilled_upload_keeps_the_name_it_was_given import _refill, _sources, _upload

NAMES = ["ann lee", "ann_lee"]


@pytest.fixture
def two(install, monkeypatch):  # noqa: F811
    """`ann lee` and `ann_lee`, with a file each in the one folder both names
    lead to, as uploads were kept before, and one nobody recorded."""
    import routes.personal_routes as pr
    from src import auth_manager_access
    from src.personal_docs import PersonalDocsManager
    from src.rag_singleton import get_rag_manager
    root = install.root / "personal_uploads"
    monkeypatch.setattr(pr, "UPLOADS_DIR", str(root))
    accounts = list(NAMES)
    monkeypatch.setattr(auth_manager_access, "shared_auth_manager", lambda: SimpleNamespace(
        list_users=lambda: [{"username": n, "is_admin": False} for n in accounts]))
    docs = PersonalDocsManager(str(install.personal_dir))
    folder = root / "ann_lee"
    folder.mkdir(parents=True)
    rag = get_rag_manager()
    for owner, name, text in (("ann lee", "beach.md", "A beach holiday trip."),
                              ("ann_lee", "pasta.md", "A pasta recipe for dinner.")):
        (folder / name).write_text(text, encoding="utf-8")
        rag.add_document(text, {"source": str(folder / name), "filename": name,
                                "directory": str(folder), "owner": owner, "chunk_id": 0})
        docs.add_directory(str(folder), index=False, owner=owner)
    (folder / "scan.pdf").write_bytes(b"\x00\x01 no text in it")
    state = SimpleNamespace(personal_docs_manager=docs)
    return SimpleNamespace(accounts=accounts, docs=docs, folder=folder, root=root, rag=rag, state=state)


def _erase(two, name):
    from routes.personal_routes import erase_personal_uploads
    from src.account_data import _untold_uploads
    two.accounts.remove(name)
    n = erase_personal_uploads(name, personal_docs_manager=two.docs, rag_manager=two.rag)
    return n, _untold_uploads(two.state, [name])


def test_two_names_never_have_one_folder(tmp_path, monkeypatch):
    import routes.personal_routes as pr
    monkeypatch.setattr(pr, "UPLOADS_DIR", str(tmp_path))
    names = ["ann lee", "ann_lee", "李雷", "жора", "unnamed", "ann (work)", "ann_work", "a" * 85, "a" * 80, "zoé", "zoe"]
    folders = [pr._personal_upload_dir_for_owner(n) for n in names]
    assert len(set(folders)) == len(names)
    assert all(Path(f).parent == tmp_path for f in folders)
    assert [Path(folders[i]).name for i in (1, 4, 6)] == ["ann_lee", "unnamed", "ann_work"]


def test_a_new_upload_goes_to_the_persons_own_folder_and_both_stay_found(two):
    _upload(two.docs, "ann lee", [("flight.md", "The flight for the holiday leaves at nine.")])
    [new] = two.root.glob("ann_lee~*/flight.md")
    assert two.docs.owners_under(str(new.parent)) == {str(new): "ann lee"}
    assert {f for f, _p in _sources("vacation", "ann lee")} == {"beach.md", "flight.md"}
    assert [f for f, _p in _sources("dinner", "ann_lee")] == ["pasta.md"]


@pytest.mark.parametrize("goes,stays", [("ann lee", "ann_lee"), ("ann_lee", "ann lee")])
def test_erasing_one_leaves_the_others_files_and_says_what_it_could_not_tell(two, goes, stays):
    kept, gone = (("pasta.md", "beach.md") if goes == "ann lee" else ("beach.md", "pasta.md"))
    n, untold = _erase(two, goes)
    assert n == 1 and sorted(os.listdir(two.folder)) == sorted([kept, "scan.pdf"])
    assert untold == [f"1 personal knowledge upload that may be {stays}'s"]
    assert _sources("vacation dinner", goes) == []
    assert [f for f, _p in _sources("vacation dinner", stays)] == [kept]
    assert two.docs.directory_owners[str(two.folder)] == stays
    # Nobody else's name leads there once the other goes too, so it all goes.
    assert _erase(two, stays) == (2, [])
    assert not two.folder.exists() and str(two.folder) not in two.docs.get_indexed_directories()


def test_the_whole_erase_says_what_is_left_and_spares_the_other(two, monkeypatch, tmp_path):
    from src import account_data
    monkeypatch.setattr(account_data, "_erase_rows", lambda keys: {})
    two.accounts.remove("ann lee")
    report = account_data.erase_owner(two.state, ["ann lee"])
    assert report["erased"].get("personal knowledge uploads") == 1
    assert "1 personal knowledge upload that may be ann_lee's" in report["left"]
    assert (two.folder / "pasta.md").exists()


def test_renaming_one_moves_only_their_files(two):
    from routes.personal_routes import rename_personal_upload_owner
    two.accounts[0] = "bob"
    out = rename_personal_upload_owner("ann lee", "bob", personal_docs_manager=two.docs, rag_manager=two.rag)
    assert out["moved_files"] == 1
    assert os.listdir(two.root / "bob") == ["beach.md"]
    assert sorted(os.listdir(two.folder)) == ["pasta.md", "scan.pdf"]
    assert [f for f, _p in _sources("vacation", "bob")] == ["beach.md"]
    assert [f for f, _p in _sources("dinner", "ann_lee")] == ["pasta.md"]
    assert two.docs.directory_owners == {str(two.folder): "ann_lee", str(two.root / "bob"): "bob"}


def test_a_rename_onto_the_shared_folder_keeps_both(two):
    from routes.personal_routes import rename_personal_upload_owner
    two.accounts[:] = ["ann lee", "bob"]
    _upload(two.docs, "bob", [("bread.md", "Bake bread for dinner.")])
    two.accounts[1] = "ann_lee"
    rename_personal_upload_owner("bob", "ann_lee", personal_docs_manager=two.docs, rag_manager=two.rag)
    assert (two.folder / "bread.md").exists()
    n, _untold = _erase(two, "ann lee")
    assert n == 1 and sorted(os.listdir(two.folder)) == ["bread.md", "pasta.md", "scan.pdf"]


def test_an_index_that_comes_back_empty_gives_each_their_own_words(install, two):  # noqa: F811
    two.docs.refill_vector_index()      # a start with the index whole writes down whose they are
    _refill(install)
    assert [f for f, _p in _sources("vacation dinner", "ann lee")] == ["beach.md"]
    assert [f for f, _p in _sources("vacation dinner", "ann_lee")] == ["pasta.md"]


def test_a_shared_folder_nobody_recorded_is_given_to_neither(install, two):  # noqa: F811
    _refill(install)
    assert _sources("vacation dinner", "ann lee") == _sources("vacation dinner", "ann_lee") == []


def test_a_name_is_not_held_by_another_persons_uploads(two):
    from src.account_data import _file_stores_holding
    two.accounts.remove("ann lee")
    held = _file_stores_holding(["ann lee"], two.state)
    assert "personal knowledge uploads" in held      # their own are still there
    os.remove(two.folder / "beach.md")
    assert not [s for s in _file_stores_holding(["ann lee"], two.state) if "personal" in s]


def test_the_export_holds_only_the_persons_own(two, tmp_path):
    from src import account_data
    manifest = {"counts": {}, "left_out": []}
    with zipfile.ZipFile(tmp_path / "x.zip", "w") as zf:
        account_data._export_files(zf, two.state, ["ann lee"], manifest)
        assert [n for n in zf.namelist() if "knowledge" in n] == ["files/knowledge/beach.md"]
    assert manifest["left_out"] == ["1 personal knowledge upload that may be ann_lee's"]


def test_deleting_a_file_from_the_index_removes_only_the_callers_own(two, monkeypatch):
    import asyncio
    import routes.personal_routes as pr
    monkeypatch.setattr(pr, "get_rag_manager", lambda: two.rag)
    router = pr.setup_personal_routes(two.docs, None, True)
    [delete] = [r.endpoint for r in router.routes if r.path == "/api/personal/file"]

    def go(name):
        return asyncio.run(delete(filepath=str(two.folder / name), owner="ann_lee", _operator=None))["deleted_from_disk"]
    assert go("beach.md") is False and go("scan.pdf") is False
    assert (two.folder / "beach.md").exists() and (two.folder / "scan.pdf").exists()
    assert go("pasta.md") is True and not (two.folder / "pasta.md").exists()
