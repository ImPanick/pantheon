# SPDX-License-Identifier: AGPL-3.0-or-later
"""A file staged for a mail belongs to the person who staged it: only they send,
schedule or remove it, and it goes when their account does. The same holds for
the files taken out of their mail and what was noted about their reminders."""
import textwrap

import pytest

from tests.helpers.gated_app import gated_app_probe

PROBE = textwrap.dedent('''
    import sqlite3
    from pathlib import Path
    from email.mime.multipart import MIMEMultipart
    from core.database import EmailAccount, SessionLocal
    from routes import email_helpers as eh
    from src.constants import DATA_DIR
    from src.mail_attachment_paths import attachment_scope_dir

    ada, bob = client(ADMIN), client(MEMBER)
    PW = "another-horse-battery"

    def person(name):
        assert ada.post("/api/auth/users", json={"username": name, "password": PW}).status_code == 200
        _tokens[name] = _auth.create_session_trusted(name)
        return client(name)

    def stage(c, name="Plan: final?.txt"):
        return c.post("/api/email/compose-upload", files={"file": (name, b"words", "text/plain")}).json()["token"]

    def kept(token):
        key = token.split("_")[0]
        return sorted(p.suffix for p in eh.COMPOSE_UPLOADS_DIR.iterdir() if p.name.startswith(key))

    def scheduled(c, tokens):
        got = c.post("/api/email/schedule", json={"to": "x@example.test", "subject": "s", "body": "b",
                     "send_at": "2037-01-01T10:00:00Z", "attachments": tokens}).json()
        conn = sqlite3.connect(str(eh.SCHEDULED_DB))
        row = conn.execute("select attachments from scheduled_emails where id = ?", (got["id"],)).fetchone()
        conn.close()
        return json.loads(row[0])

    amy = person("amy")
    token, bobs = stage(amy), stage(bob)
    whole = kept(token)
    sidecar = token.split("_")[0] + ".owner"
    for name in (token, sidecar):
        bob.delete("/api/email/compose-upload/" + name)
    RESULT["after_someone_else"] = kept(token) == whole and len(whole)
    RESULT["scheduled_by_someone_else"] = scheduled(bob, [token, bobs]) == [bobs]
    RESULT["scheduled_by_its_owner"] = scheduled(amy, [token]) == [token]

    def for_sending(owner):
        return eh.own_compose_uploads([token, bobs], owner)
    RESULT["sent_by"] = [for_sending("amy") == [token], for_sending(MEMBER) == [bobs]]
    unmarked = "0" * 32 + "_old.txt"          # staged before files carried an owner
    (eh.COMPOSE_UPLOADS_DIR / unmarked).write_text("x")
    RESULT["unmarked"] = eh.own_compose_uploads([unmarked], MEMBER) == [unmarked]
    mine = stage(amy)
    amy.delete("/api/email/compose-upload/" + mine)
    RESULT["removed_by_its_owner"] = kept(mine)

    def fill(name):
        db = SessionLocal()
        db.add(EmailAccount(id="mail-" + name, owner=name, name="m", imap_host="h", imap_user="u"))
        db.commit(); db.close()
        for account in ("mail-" + name, None):
            folder = attachment_scope_dir(eh.ATTACHMENTS_DIR, "INBOX", "4", owner=name, account_id=account)
            folder.mkdir(parents=True); (folder / "a.txt").write_text(name)
        Path(DATA_DIR, "note_pings_%s.json" % name).write_text("{}")

    def found(name):
        texts = sorted(p.read_text() for p in eh.ATTACHMENTS_DIR.rglob("a.txt"))
        return [texts.count(name), Path(DATA_DIR, "note_pings_%s.json" % name).exists()]

    fill("amy"); fill(MEMBER)
    assert ada.put("/api/auth/users/amy/rename", json={"username": "amelia"}).status_code == 200
    RESULT["renamed"] = [eh.own_compose_uploads([token], "amelia") == [token],
                         eh.own_compose_uploads([token], "amy") == [],
                         Path(DATA_DIR, "note_pings_amelia.json").exists(),
                         attachment_scope_dir(eh.ATTACHMENTS_DIR, "INBOX", "4", owner="amelia",
                                              account_id="mail-amy").joinpath("a.txt").exists()]
    gone = ada.request("DELETE", "/api/auth/users", json={"username": "amelia"}).json()
    RESULT["deleted"] = {"left": gone["left"], "staged": kept(token), "from_mail": found("amy")[0],
                         "pings": Path(DATA_DIR, "note_pings_amelia.json").exists()}
    RESULT["bobs"] = [len(kept(bobs)) == len(whole)] + found(MEMBER)
''')


@pytest.fixture(scope="module")
def answers(tmp_path_factory):
    return gated_app_probe(tmp_path_factory.mktemp("staged"), PROBE)


def test_only_the_person_who_staged_a_file_sends_schedules_or_removes_it(answers):
    assert answers["after_someone_else"] == 3   # the file, its name and whose it is
    assert answers["scheduled_by_someone_else"] and answers["scheduled_by_its_owner"]
    assert answers["sent_by"] == [True, True]
    assert answers["removed_by_its_owner"] == []


def test_a_file_staged_before_they_carried_an_owner_still_goes_out(answers):
    assert answers["unmarked"]


def test_mail_files_move_with_a_rename_and_go_with_the_account(answers):
    assert answers["renamed"] == [True] * 4
    assert answers["deleted"] == {"left": [], "staged": [], "from_mail": 0, "pings": False}
    assert answers["bobs"] == [True, 2, True]
