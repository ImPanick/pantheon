# SPDX-License-Identifier: AGPL-3.0-or-later
"""Deleting or moving a mail removes that mail and no other from the folder.

A mail program can mark messages deleted and leave them in the folder, so the
person can change their mind. Pantheon's own delete and move end by expunging,
and only what Pantheon was asked to remove may go: the messages somebody else
marked stay, still marked, whether or not the server can expunge by UID.

And clearing the reminders into Trash moves them there: one the server would
not copy stays where it is.

Driven through the real functions of the Email page, the pollers and the
agent's mail tools, over a folder held in memory that answers the way
`imaplib` does.
"""
import imaplib
from contextlib import contextmanager

import pytest

import mcp_servers.email_server as agent_mail
import routes.email_helpers as helpers
import routes.email_routes as mail


class Folder:
    """Messages 5, 6 and 7 in INBOX; 7 was marked deleted by another program."""

    def __init__(self, *, uidplus, trash="Trash", move=False, copies=True):
        self.uidplus, self.trash, self.move, self.copies = uidplus, trash, move, copies
        self.flags = {5: set(), 6: set(), 7: {"\\Deleted"}}
        self.in_trash = []

    def _set(self, text):
        text = text.decode() if isinstance(text, bytes) else str(text)
        return [int(u) for u in text.split(",") if int(u) in self.flags]

    def select(self, *a, **k): return "OK", [b"3"]
    def logout(self): return "BYE", [b""]
    def list(self, *a): return "OK", [b'(\\HasNoChildren) "/" "INBOX"',
                                      f'(\\HasNoChildren \\Trash) "/" "{self.trash}"'.encode()]

    def uid(self, cmd, *args):
        cmd = cmd.upper()
        if cmd == "SEARCH":
            want = str(args[-1])
            found = [u for u, f in self.flags.items()
                     if ("\\Deleted" in f if want == "DELETED" else True)]
            if want.isdigit() or want.startswith("UID "):
                found = [u for u in found if u == int(want.split()[-1])]
            return "OK", [" ".join(map(str, found)).encode()]
        if cmd == "FETCH":
            return "OK", [f"{u} (UID {u})".encode() for u in self._set(args[0])] or [None]
        if cmd == "MOVE" and not self.move:
            return "NO", [b"no MOVE"]
        if cmd == "COPY":
            to = args[1].strip('"')
            if to != self.trash or not self.copies:
                return "NO", [b"[TRYCREATE] no such folder"]
            self.in_trash += self._set(args[0])
            return "OK", [b""]
        if cmd == "STORE":
            for u in self._set(args[0]):
                (self.flags[u].add if args[1].startswith("+") else self.flags[u].discard)(args[2])
            return "OK", [b"1 (UID 5)"]
        if cmd == "EXPUNGE":
            if not self.uidplus:
                raise imaplib.IMAP4.error("UID command error: BAD [b'unknown command']")
            for u in self._set(args[0]):
                if "\\Deleted" in self.flags[u]:
                    del self.flags[u]
            return "OK", [b""]
        raise AssertionError(cmd)

    def expunge(self):
        self.flags = {u: f for u, f in self.flags.items() if "\\Deleted" not in f}
        return "OK", [b""]


@pytest.fixture(params=[True, False], ids=["the server expunges by UID", "it does not"])
def folder(request, monkeypatch):
    box = Folder(uidplus=request.param)
    monkeypatch.setattr(helpers, "_imap_connect", lambda *a, **k: box)
    monkeypatch.setattr(agent_mail, "_imap_connect", lambda *a, **k: box)
    monkeypatch.setattr(agent_mail, "_load_config", lambda *a, **k: {"trash_folder": "Trash",
                                                                     "archive_folder": "Archive"})

    @contextmanager
    def _open(*a, **k):
        yield box
    monkeypatch.setattr(mail, "_imap", _open)
    monkeypatch.setattr(mail, "_email_index_delete", lambda *a, **k: None)
    monkeypatch.setattr(mail, "_get_email_config", lambda *a, **k: {"from_address": "me@example.test"})
    return box


def _route(name):
    from fastapi.routing import APIRoute
    router = mail.setup_email_routes()
    return next(r.endpoint for r in router.routes if isinstance(r, APIRoute) and r.endpoint.__name__ == name)


WAYS = {
    "the Email page's move": lambda box: mail._move_email_message(box, "5", "Trash", role="trash"),
    "the Email page's Delete Permanently":
        lambda box: _route("delete_email_permanent")(uid="5", folder="INBOX", account_id=None, owner="rowan"),
    "the pollers' move": lambda box: helpers._imap_move(b"5", "Trash"),
    "the agent's delete": lambda box: agent_mail._delete_email("5"),
    "the agent's permanent delete": lambda box: agent_mail._delete_email("5", permanent=True),
    "the agent's move of several": lambda box: agent_mail._bulk_move(["5"], "INBOX", "Trash", role="trash"),
    "the agent's delete of several": lambda box: agent_mail._bulk_set_flag(["5"], "INBOX", "\\Deleted"),
}


@pytest.mark.parametrize("way", WAYS, ids=list(WAYS))
def test_only_the_chosen_message_goes(folder, way):
    answer = WAYS[way](folder)
    assert answer and (not isinstance(answer, dict) or answer["success"])
    assert sorted(folder.flags) == [6, 7]
    assert folder.flags[7] == {"\\Deleted"}, "it is still marked, as its program left it"


@pytest.mark.parametrize("permanent", [False, True])
def test_clearing_the_reminders_takes_only_the_reminders(folder, permanent, monkeypatch):
    real = folder.uid
    monkeypatch.setattr(folder, "uid", lambda cmd, *a: (
        ("OK", [b"5"]) if cmd == "SEARCH" and a[-1] != "DELETED" else real(cmd, *a)))
    folder.trash = "[Gmail]/Trash"
    answer = _route("delete_pantheon_reminder_emails")(account_id=None, permanent=permanent, owner="rowan")
    assert answer["success"] and answer["deleted"] >= 1
    assert sorted(folder.flags) == [6, 7]
    assert folder.in_trash == ([] if permanent else [5])


def test_a_reminder_that_could_not_go_to_trash_stays(folder, monkeypatch):
    real = folder.uid
    monkeypatch.setattr(folder, "uid", lambda cmd, *a: (
        ("OK", [b"5"]) if cmd == "SEARCH" and a[-1] != "DELETED" else real(cmd, *a)))
    folder.copies = False
    answer = _route("delete_pantheon_reminder_emails")(account_id=None, permanent=False, owner="rowan")
    assert answer["deleted"] == 0
    assert folder.flags == {5: set(), 6: set(), 7: {"\\Deleted"}}


def test_a_server_that_cannot_set_the_others_aside_removes_nothing(monkeypatch):
    from src.imap_expunge import expunge_only
    box = Folder(uidplus=False)
    box.flags[5] = {"\\Deleted"}
    real = box.uid
    monkeypatch.setattr(box, "uid", lambda cmd, *a: (
        ("NO", [b""]) if cmd == "STORE" else real(cmd, *a)))
    assert expunge_only(box, ["5"]) is False
    assert sorted(box.flags) == [5, 6, 7]
