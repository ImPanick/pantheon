# SPDX-License-Identifier: AGPL-3.0-or-later
"""When a shared Code project is taken from someone, it ends everywhere they had
it: their terminals in it, what else runs there, and any folder check that went
by what the workstation was last told. However it was taken, and without the
owner or them doing anything in the workstation."""
import asyncio
import grp
import pwd
from datetime import timedelta
from types import SimpleNamespace

import pytest

from src import groups, workstation_access
from tests.helpers.shared_code_project import as_, give, own_project, shared, world  # noqa: F401


def _open(w, who, project):
    got = w.client.post("/api/code/term/open", headers=as_(who),
                        json={"project": project, "rows": 20, "cols": 80})
    assert got.status_code == 200, got.text
    return got.json()["id"]


def _terms(w, who):
    return {p["id"] for p in w.client.get("/api/code/term/list", headers=as_(who)).json()["procs"]}


def _unshare(w, project, group):
    [share] = [s for s in w.client.get(f"/api/code/projects/{project['id']}/shares", headers=as_("ada")).json()["shares"]]
    assert w.client.delete(f"/api/code/projects/{project['id']}/shares/{share['id']}",
                           headers=as_("ada")).status_code == 200


def _run_out(w, project, group):
    from core.database import Grant, utcnow_naive
    s = w.db()
    s.query(Grant).filter(Grant.kind == "project").update({Grant.expires_at: utcnow_naive() - timedelta(minutes=1)})
    s.commit()
    s.close()


ENDINGS = {
    "taken back": _unshare,
    "run out": _run_out,
    "removed from the group": lambda w, p, g: groups.remove_member(w.am, "ada", g, "bob"),
    "left the group": lambda w, p, g: groups.remove_member(w.am, "bob", g, "bob"),
    "the group archived": lambda w, p, g: groups.update(w.am, "ada", g, archived=True),
}


@pytest.mark.parametrize("ending", ENDINGS)
def test_a_terminal_in_it_ends_and_the_persons_others_stay(world, monkeypatch, ending):  # noqa: F811
    w = world
    project = shared(w)
    group = groups.create(w.am, "ada", "Shop")["id"]
    groups.add_member(w.am, "ada", group, "bob")
    give(w, project["id"], group=group, role="editor")
    own = own_project(w, "bob", {"mine.py": "1\n"})
    adas, bobs, elsewhere = _open(w, "ada", project["path"]), _open(w, "bob", project["path"]), _open(w, "bob", own)
    assert _terms(w, "bob") >= {bobs, elsewhere}

    ENDINGS[ending](w, project, group)
    asyncio.run(workstation_access.keep_shares())   # what the server does twice a minute
    left = _terms(w, "bob")
    assert bobs not in left and elsewhere in left
    assert adas in _terms(w, "ada")


def test_their_next_request_ends_it_without_waiting(world):  # noqa: F811
    from routes import code_routes
    w = world
    project = shared(w)
    give(w, project["id"], name="bob", role="editor")
    term = _open(w, "bob", project["path"])
    _unshare(w, project, None)
    code_routes._shares_asked.clear()
    got = w.client.post("/api/code/term/read", headers=as_("bob"), json={"id": term, "since": 0})
    assert got.status_code >= 400, got.text


def test_a_folder_is_judged_by_who_edits_it_now(world):  # noqa: F811
    from src.agent_tools.workstation_tools import vet_workspace
    w = world
    project = shared(w)
    give(w, project["id"], name="bob", role="editor")
    assert asyncio.run(vet_workspace("bob", project["path"])) == project["path"]
    _unshare(w, project, None)
    assert asyncio.run(vet_workspace("bob", project["path"])) is None
    assert asyncio.run(vet_workspace("ada", project["path"])) == project["path"]


def test_a_database_that_cannot_say_ends_nothing(world, monkeypatch):  # noqa: F811
    from src import code_projects
    w = world
    project = shared(w)
    give(w, project["id"], name="bob", role="editor")
    term = _open(w, "bob", project["path"])

    def down(db=None):
        raise RuntimeError("no database")
    monkeypatch.setattr(code_projects, "daemon_map", down)
    asyncio.run(workstation_access.keep_shares())
    assert term in _terms(w, "bob")


# ── the container's accounts, one Unix group to a project ───────────────────

def test_the_projects_group_is_emptied_and_what_held_it_ends(tmp_path, monkeypatch):
    from workstation import agentd, protocol as P, ubuntu
    kept, gone = "shop-00000001", "site-00000002"
    ann, bob = "pw-ann-00000001", "pw-bob-00000002"
    members = {P.shared_project_group(kept): [ann, bob], P.shared_project_group(gone): [ann, bob], "staff": [bob]}
    gids = {name: 700 + n for n, name in enumerate(members)}
    monkeypatch.setattr(grp, "getgrall", lambda: [
        SimpleNamespace(gr_name=n, gr_gid=gids[n], gr_mem=list(m)) for n, m in members.items()])
    monkeypatch.setattr(pwd, "getpwnam", lambda name: SimpleNamespace(pw_uid={ann: 20001, bob: 20002}[name]))

    def run(argv):
        assert argv[:2] == ["gpasswd", "-M"]
        members[argv[3]] = [a for a in argv[2].split(",") if a]
    monkeypatch.setattr(ubuntu, "_run_root", run)
    ended = []
    monkeypatch.setattr(ubuntu, "kill_processes", lambda uid, group=None: ended.append((uid, group)))

    def folders(self):
        for slug, accounts in self.shared_projects.items():
            run(["gpasswd", "-M", ",".join(accounts), P.shared_project_group(slug)])
    monkeypatch.setattr(ubuntu.UbuntuSystem, "make_shared_dirs", folders)
    system = ubuntu.UbuntuSystem.__new__(ubuntu.UbuntuSystem)
    agentd.System.set_shared_projects(system, {kept: [ann, bob], gone: [ann, bob]})

    system.set_shared_projects({kept: [ann]})
    assert members == {P.shared_project_group(kept): [ann], P.shared_project_group(gone): [], "staff": [bob]}
    assert sorted(ended) == [(20001, 701), (20002, 700), (20002, 701)]
    ended.clear()
    system.set_shared_projects({kept: [ann]})
    assert not ended


def test_only_what_holds_the_group_is_ended(tmp_path):
    from workstation import ubuntu
    proc = tmp_path / "proc"
    for pid, uid, groups_ in ((101, 20002, "700 20002"), (102, 20002, "20002"), (103, 20001, "700")):
        (proc / str(pid)).mkdir(parents=True)
        (proc / str(pid) / "status").write_text(
            f"State:\tS (x)\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\nGid:\t{uid}\t{uid}\t{uid}\t{uid}\nGroups:\t{groups_} \n")
    killed = []

    def kill(pid, _sig):
        killed.append(pid)
        (proc / str(pid) / "status").unlink()
    assert ubuntu.kill_processes(20002, group=700, proc=proc, kill=kill, pause=0) == 1
    assert killed == [101]
