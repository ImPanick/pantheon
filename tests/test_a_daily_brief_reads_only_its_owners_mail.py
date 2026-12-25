# SPDX-License-Identifier: AGPL-3.0-or-later
"""A daily brief lists mail from its owner's own mailbox and nobody else's.

The brief is a scheduled action any member may add. It asked for a mailbox
without saying whose, and that lookup answers with the install's default
account, so a member with no mail of their own got another person's unread
count, senders and subjects.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as cdb
from routes import email_helpers
from src import builtin_actions


class _Inbox:
    """One unread message, from someone whose name says whose mailbox it is."""

    def __init__(self, user):
        self.user = user

    def select(self, *_a, **_k):
        return "OK", [b"1"]

    def uid(self, command, *_a):
        if command == "SEARCH":
            return "OK", [b"7"]
        return "OK", [(b"7 (UID 7 BODY[] {1}", f"From: Clinic <c@x.test>\r\nSubject: results for {self.user}\r\n\r\n".encode())]

    def logout(self):
        return "BYE", [b""]


@pytest.fixture
def mail(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for model in (cdb.CalendarCal, cdb.CalendarEvent, cdb.Note, cdb.EmailAccount):
        model.__table__.create(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(cdb, "SessionLocal", factory)
    monkeypatch.setattr("src.auth_manager_access.shared_auth_manager",
                        lambda: SimpleNamespace(is_configured=True))
    monkeypatch.setattr("src.mail_reach.runs_instance", lambda owner: owner == "ana")
    # The sign-in names the mailbox that was opened.
    opened = []
    monkeypatch.setattr(email_helpers, "_open_imap_connection", lambda *_a, **_k: _Inbox(""))

    def sign_in(conn, cfg):
        conn.user = cfg["imap_user"]
        opened.append(cfg["imap_user"])

    monkeypatch.setattr(email_helpers._mail_auth, "authenticate_imap", sign_in)

    def account(owner, *, default=False):
        with factory() as db:
            db.add(cdb.EmailAccount(id=f"acc-{owner}", owner=owner, name=owner, is_default=default, enabled=True,
                                    imap_host="imap.example.com", imap_port=993, imap_user=f"{owner}@example.com",
                                    imap_password="x", from_address=f"{owner}@example.com"))
            db.commit()

    yield account, opened
    engine.dispose()


def _brief(owner):
    text, ok = asyncio.run(builtin_actions.action_daily_brief(owner))
    assert ok, text
    return text


def test_a_member_with_no_mailbox_gets_a_brief_without_mail(mail):
    account, opened = mail
    account("ana", default=True)
    text = _brief("ben")
    assert opened == [], f"{opened[0]} was opened for ben"
    assert "results for" not in text and "Clinic" not in text, text


def test_each_person_is_told_of_their_own_mail(mail):
    account, opened = mail
    account("ana", default=True)
    account("ben")
    assert "results for ben@example.com" in _brief("ben")
    assert "results for ana@example.com" in _brief("ana")
    assert opened == ["ben@example.com", "ana@example.com"]
