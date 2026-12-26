# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2451`: a backup is sealed with a passphrase, and every old one restores.

`scripts/pantheon-backup snapshot` wrote a plain tarball holding the data key
beside every secret that key opens. It is sealed now, chunk by chunk, so a
backup of any size is written and read without being held; a wrong passphrase,
a cut, a changed, a moved or a borrowed chunk is refused before the live
`data/` is touched; `--plain` still writes the old kind; and in a container,
where `data/` is a mount no rename can move, a restore works inside it.

The real command is run, as a person runs it, on a repository of its own.
"""
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.helpers.cli_loader import load_script

ROOT = Path(__file__).resolve().parents[1]
PASS = "a passphrase of some length"


@pytest.fixture
def repo(tmp_path):
    """The command in a checkout of its own, with a `data/` worth keeping."""
    root = tmp_path / "pantheon"
    shutil.copytree(ROOT / "scripts" / "_lib", root / "scripts" / "_lib")
    shutil.copy(ROOT / "scripts" / "pantheon-backup", root / "scripts" / "pantheon-backup")
    data = root / "data"
    (data / "personal").mkdir(parents=True)
    (data / ".app_key").write_text("the-data-key")
    os.chmod(data / ".app_key", 0o600)
    (data / "auth.json").write_text('{"users": {"ada": {}}}')
    (data / "personal" / "big.bin").write_bytes(os.urandom(3 * 1024 * 1024 + 17))
    con = sqlite3.connect(data / "app.db")
    con.execute("CREATE TABLE t (x TEXT)")
    con.execute("INSERT INTO t VALUES ('kept')")
    con.commit()
    con.close()
    return root


def run(repo, *args, passphrase=PASS, stdin=None, **env):
    full = {**os.environ, **env}
    full.pop("PANTHEON_BACKUP_PASSPHRASE", None)
    if passphrase is not None:
        full["PANTHEON_BACKUP_PASSPHRASE"] = passphrase
    return subprocess.run([sys.executable, "scripts/pantheon-backup", *args], cwd=repo, env=full,
                          capture_output=True, input=stdin, stdin=None if stdin is not None else subprocess.DEVNULL,
                          timeout=120, check=False)


def ok(done):
    assert done.returncode == 0, done.stderr.decode()
    return json.loads(done.stdout)


def snapshot(repo, *args, **kw):
    return Path(ok(run(repo, "snapshot", *args, **kw))["path"])


def state(repo):
    con = sqlite3.connect(repo / "data" / "app.db")
    try:
        row = con.execute("SELECT x FROM t").fetchone()[0]
    finally:
        con.close()
    return {"key": (repo / "data" / ".app_key").read_text(), "db": row,
            "big": (repo / "data" / "personal" / "big.bin").read_bytes()}


def test_a_snapshot_is_sealed_and_gives_nothing_away_without_its_passphrase(repo):
    path = snapshot(repo)
    raw = path.read_bytes()

    assert path.suffix == ".pbk"
    assert path.stat().st_mode & 0o777 == 0o600
    assert b"the-data-key" not in raw and b"auth.json" not in raw
    with pytest.raises(tarfile.TarError):
        tarfile.open(path, "r:*")
    assert not list(path.parent.glob("*.partial"))
    said = ok(run(repo, "verify", str(path)))
    assert said["sealed"] is True and said["members"] == 4
    listed = ok(run(repo, "list"))
    assert [(e["name"], e["sealed"]) for e in listed] == [(path.name, True)]


def test_with_no_passphrase_nothing_is_written_and_the_way_to_give_one_is_said(repo):
    refused = run(repo, "snapshot", passphrase=None)
    assert refused.returncode != 0
    said = refused.stderr.decode()
    assert "--passphrase-file" in said and "PANTHEON_BACKUP_PASSPHRASE" in said and "--plain" in said
    assert not (repo / "backups").exists() or not list((repo / "backups").iterdir())

    short = run(repo, "snapshot", passphrase="too short")
    assert short.returncode != 0 and "12 characters" in short.stderr.decode()


def test_plain_is_still_there_for_whoever_asks_and_says_what_it_is(repo):
    done = run(repo, "snapshot", "--plain", passphrase=None)
    path = Path(ok(done)["path"])
    assert path.name.endswith(".tar.gz") and "not sealed" in done.stderr.decode()
    with tarfile.open(path, "r:gz") as tar:
        assert "data/.app_key" in tar.getnames()
    assert ok(run(repo, "verify", str(path), passphrase=None))["sealed"] is False


def test_a_sealed_backup_comes_back_whole_and_the_state_before_it_is_kept(repo):
    before = state(repo)
    path = snapshot(repo)
    (repo / "data" / "auth.json").write_text("changed since")
    (repo / "data" / ".app_key").write_text("another-key")

    said = ok(run(repo, "restore", str(path), "--yes"))

    assert state(repo) == before
    assert (repo / "data" / ".app_key").stat().st_mode & 0o777 == 0o600
    stash = Path(said["previous_data_stashed_at"])
    assert (stash / "auth.json").read_text() == "changed since"
    assert not list(repo.glob("data.restoring-*"))


def test_a_tarball_from_before_this_restores_as_it_always_did(repo, tmp_path):
    """Written here as the old command wrote it: gzip, seekable, no seal."""
    before = state(repo)
    old = tmp_path / "pantheon-backup-20260101-120000.tar.gz"
    with tarfile.open(old, "w:gz") as tar:
        for p in sorted((repo / "data").rglob("*")):
            if p.is_file():
                tar.add(p, arcname=str(p.relative_to(repo)))
    shutil.rmtree(repo / "data")

    said = ok(run(repo, "restore", str(old), "--yes", passphrase=None))
    assert state(repo) == before and said["previous_data_stashed_at"] is None


def _chunks(raw: bytes):
    """(header, [sealed chunks]) of a sealed file."""
    size = int.from_bytes(raw[8:12], "big")
    head, body = raw[:12 + size], raw[12 + size:]
    step = json.loads(head[12:])["chunk"] + 16
    return head, [body[i:i + step] for i in range(0, len(body), step)]


def _damaged(raw: bytes, other: bytes):
    head, parts = _chunks(raw)
    assert len(parts) >= 3
    flipped = bytearray(raw)
    flipped[len(head) + len(parts[0]) + 100] ^= 1
    kdf = head.replace(b'"n": 131072', b'"n": 262144')
    assert kdf != head
    return {
        "a byte changed": bytes(flipped),
        "the last chunk gone": head + b"".join(parts[:-1]),
        "cut in the middle of one": raw[:-40],
        "two chunks swapped": head + parts[1] + parts[0] + b"".join(parts[2:]),
        "a chunk dropped": head + parts[0] + b"".join(parts[2:]),
        "a chunk repeated": head + parts[0] + parts[0] + b"".join(parts[1:]),
        "a chunk of another backup": head + parts[0] + _chunks(other)[1][1] + b"".join(parts[2:]),
        "something added at the end": raw + b"x",
        "the header changed": kdf + b"".join(parts),
        "only the header": head,
        "no header": raw[:10],
    }


def test_a_damaged_sealed_backup_is_refused_before_anything_is_touched(repo, tmp_path):
    raw, other = snapshot(repo, "--out", "a.pbk"), snapshot(repo, "--out", "b.pbk")
    (repo / "data" / "auth.json").write_text("live")
    before = state(repo)
    for what, blob in _damaged((repo / raw).read_bytes(), (repo / other).read_bytes()).items():
        bad = tmp_path / "bad.pbk"
        bad.write_bytes(blob)
        for command in (("verify", str(bad)), ("restore", str(bad), "--yes")):
            done = run(repo, *command)
            assert done.returncode != 0, (what, command[0])
            assert b"Traceback" not in done.stderr, (what, done.stderr.decode())
        assert state(repo) == before and (repo / "data" / "auth.json").read_text() == "live", what
        assert not list(repo.glob("data.*")), what

    wrong = run(repo, "restore", str(raw), "--yes", passphrase="not the passphrase")
    assert wrong.returncode != 0 and "passphrase does not open" in wrong.stderr.decode()
    assert (repo / "data" / "auth.json").read_text() == "live" and not list(repo.glob("data.*"))


def test_a_header_that_asks_for_more_than_this_machine_should_give_is_refused(repo, tmp_path):
    raw = (repo / snapshot(repo, "--out", "a.pbk")).read_bytes()
    head, parts = _chunks(raw)
    for field, value in (("n", 2 ** 26), ("n", 2 ** 14), ("n", 100000), ("r", 64), ("p", 9)):
        body = json.loads(head[12:])
        body["kdf"][field] = value
        new = json.dumps(body, sort_keys=True).encode()
        bad = tmp_path / "bad.pbk"
        bad.write_bytes(head[:8] + len(new).to_bytes(4, "big") + new + b"".join(parts))
        done = run(repo, "verify", str(bad))
        assert done.returncode != 0 and "damaged" in done.stderr.decode(), (field, value)


def test_a_backup_goes_down_a_pipe_and_comes_back_with_a_passphrase_file(repo, tmp_path):
    """`kubectl exec … snapshot --out - > file`: the backup on stdout, the
    report on stderr, the passphrase on stdin."""
    done = run(repo, "snapshot", "--out", "-", "--passphrase-file", "-", passphrase=None, stdin=(PASS + "\n").encode())
    assert done.returncode == 0, done.stderr.decode()
    assert json.loads(done.stderr.decode().splitlines()[-1])["files"] == 4
    path = tmp_path / "piped.pbk"
    path.write_bytes(done.stdout)
    secret = tmp_path / "pass.txt"
    secret.write_text(PASS + "\r\n")
    before = state(repo)
    shutil.rmtree(repo / "data")
    ok(run(repo, "restore", str(path), "--yes", "--passphrase-file", str(secret), passphrase=None))
    assert state(repo) == before


def test_a_snapshot_never_holds_the_whole_backup(repo):
    """64 MB of state, and the seal holds a chunk or two of it."""
    cli = load_script("pantheon-backup")

    class Sink:
        biggest = total = 0

        def write(self, data):
            self.biggest, self.total = max(self.biggest, len(data)), self.total + len(data)

    sink = Sink()
    out = cli.SealedWriter(sink, PASS.encode())
    held = 0
    for _ in range(64):
        out.write(os.urandom(1024 * 1024))
        held = max(held, len(out._buf))
    out.finish()
    assert sink.total > 64 * 1024 * 1024
    assert sink.biggest <= 1024 * 1024 + 16 and held <= 1024 * 1024


def _inside_a_mount(repo, monkeypatch, mounts):
    """The command as it stands in a container: *mounts* can't be renamed."""
    cli = load_script("pantheon-backup")
    monkeypatch.setattr(cli, "_REPO_ROOT", repo)
    monkeypatch.setattr(cli, "_DATA_DIR", repo / "data")
    monkeypatch.setattr(cli, "_BACKUP_DIR", repo / "backups")
    real = {os.path.realpath(m) for m in mounts}
    monkeypatch.setattr(cli, "_mounts_in", lambda path: real)
    rename = os.rename

    def refusing(src, dst):
        if os.path.realpath(src) in real:
            raise OSError(16, "Device or resource busy", str(src))
        return rename(src, dst)
    monkeypatch.setattr(cli.os, "rename", refusing)
    said = []
    monkeypatch.setattr(cli, "emit", lambda payload, args: said.append(payload))
    monkeypatch.setenv("PANTHEON_BACKUP_PASSPHRASE", PASS)
    return cli, said


def test_a_restore_works_where_data_is_a_mount_and_projects_is_another(repo, monkeypatch):
    projects = repo / "data" / "projects"
    (projects / "ada").mkdir(parents=True)
    (projects / "ada" / "notes.txt").write_text("in the backup")
    before = state(repo)
    path = snapshot(repo)
    cli, said = _inside_a_mount(repo, monkeypatch, [repo / "data", projects])
    (repo / "data" / "auth.json").write_text("changed since")
    (projects / "ada" / "notes.txt").write_text("changed since")
    inode = projects.stat().st_ino

    cli.cmd_restore(SimpleNamespace(path=str(path), yes=True, pretty=False))

    assert state(repo) == before
    assert (projects / "ada" / "notes.txt").read_text() == "in the backup"
    assert projects.stat().st_ino == inode                     # the mount itself stayed
    stash = Path(said[-1]["previous_data_stashed_at"])
    assert stash.parent == repo / "data" and stash.name.startswith(".before-restore-")
    assert (stash / "auth.json").read_text() == "changed since"
    assert (projects / stash.name / "ada" / "notes.txt").read_text() == "changed since"
    assert not list((repo / "data").glob(".restoring-*"))

    # And what a restore set aside is never in a later backup.
    again = snapshot(repo)
    assert ok(run(repo, "verify", str(again)))["members"] == ok(run(repo, "verify", str(path)))["members"]


def test_a_mount_from_the_same_disk_is_seen(tmp_path, monkeypatch):
    """`os.path.ismount` takes a bind mount from the same filesystem for a
    folder; the kernel's own list does not."""
    cli = load_script("pantheon-backup")
    data = tmp_path / "da ta"
    (data / "projects").mkdir(parents=True)
    listed = str(data / "projects").replace(" ", "\\040")
    real_open = open

    def fake(path, *a, **kw):
        if path == "/proc/self/mountinfo":
            return io.StringIO(f"36 35 98:0 /x {listed} rw - ext4 /dev/sda rw\n36 35 98:0 / / rw - ext4 /dev/sda rw\n")
        return real_open(path, *a, **kw)
    monkeypatch.setattr("builtins.open", fake)
    assert cli._mounts_in(data) == {str(data / "projects")}


def test_a_python_without_the_library_says_where_to_run_it(repo, tmp_path):
    blocked = tmp_path / "blocked" / "cryptography"
    blocked.mkdir(parents=True)
    (blocked / "__init__.py").write_text("raise ImportError('not installed')")
    done = run(repo, "snapshot", PYTHONPATH=str(blocked.parent))
    assert done.returncode != 0
    assert "docker compose exec" in done.stderr.decode() and "Traceback" not in done.stderr.decode()
    assert not list((repo / "backups").glob("*"))


@pytest.mark.parametrize("compose", ["docker-compose.yml", "docker-compose.gpu-nvidia.yml", "docker-compose.gpu-amd.yml"])
def test_every_compose_file_keeps_backups_on_the_host(compose):
    import yaml
    app = yaml.safe_load((ROOT / compose).read_text())["services"]["pantheon"]
    assert any(str(v).endswith(":/app/backups:z") and "APP_BACKUP_DIR:-./backups" in str(v) for v in app["volumes"])


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() != 0, reason="only root can hand a file over")
def test_run_as_root_in_the_container_the_backup_is_the_app_users(repo):
    """`docker compose exec` is root; the app, and the person on the host, are not."""
    os.chown(repo / "data", 1000, 1000)
    path = snapshot(repo)
    assert (path.stat().st_uid, path.parent.stat().st_uid) == (1000, 1000)
    assert path.stat().st_mode & 0o777 == 0o600
