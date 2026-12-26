# SPDX-License-Identifier: AGPL-3.0-or-later
"""`GET /api/auth/settings` tells each caller what is theirs to know.

It is on the no-session list so a page can ask it at any moment. A caller with
no session is answered and told nothing (the sign-in page reads it only once it
has signed in). A signed-in person who runs nothing gets what their page needs:
no credential, a collector's headers included, not where the operator's own
reminders go, and not what another person keeps for their mail account. An
admin still gets the settings they edit.

Through the real app and the real settings file (`tests/helpers/gated_app.py`).
"""
import pytest

from tests.helpers.gated_app import gated_app_probe

_PROBE = r'''
from src.settings import load_settings, save_settings
stored = load_settings()
stored.update({
    "tts_voice": "nova",
    "networks": {"home": "10.20.0.0/16"},
    "workstation_url": "http://10.20.0.9:8443",
    "otlp_headers": {"Authorization": "Bearer collector-credential", "X-Scope": "team-9"},
    "otlp_resource_attributes": {"env": "prod"},
    "reminder_ntfy_topic": "a-topic-of-mine",
    "reminder_email_to": "operator@example.com",
    "email_writing_style": "operator-style",
    "email_auto_reply_message": "operator-away",
    "email_writing_styles_by_account": {"acct-1": "somebody-elses-style"},
    "email_auto_reply_by_account": {"acct-1": {"email_auto_reply_message": "somebody-elses-away"}},
})
save_settings(stored)
def read(who):
    r = client(who).get("/api/auth/settings")
    return {"status": r.status_code, "body": r.json()}
RESULT["anonymous"] = read(None)
RESULT["member"] = read(MEMBER)
RESULT["admin"] = read(ADMIN)
RESULT["still_stored"] = {k: load_settings().get(k) for k in (
    "email_writing_styles_by_account", "email_auto_reply_by_account", "otlp_headers")}
from src.settings import without_withheld_settings
RESULT["in_the_backup"] = "email_writing_styles_by_account" in without_withheld_settings(load_settings())
'''


@pytest.fixture(scope="module")
def answered(tmp_path_factory):
    return gated_app_probe(tmp_path_factory.mktemp("settings-answer"), _PROBE)


def test_a_caller_with_no_session_is_told_nothing(answered):
    assert answered["anonymous"] == {"status": 200, "body": {}}


def test_a_member_gets_what_their_page_needs_and_no_more(answered):
    got = answered["member"]["body"]
    assert answered["member"]["status"] == 200
    assert got["tts_voice"] == "nova"
    said = repr(got)
    for private in ("collector-credential", "team-9", "a-topic-of-mine", "operator@example.com",
                    "operator-style", "operator-away", "somebody-elses-style", "somebody-elses-away"):
        assert private not in said, f"a member was told {private!r}"
    assert set(got["otlp_headers"]) == {"Authorization", "X-Scope"}, "that there is one still shows"


def test_an_admin_reads_the_settings_they_edit_and_no_ones_mail_settings(answered):
    got = answered["admin"]["body"]
    assert got["otlp_headers"]["Authorization"] == "Bearer collector-credential"
    assert got["otlp_resource_attributes"] == {"env": "prod"}
    assert got["reminder_email_to"] == "operator@example.com"
    assert "somebody-elses" not in repr(got)


def test_what_is_left_out_is_still_stored_and_still_backed_up(answered):
    assert answered["still_stored"]["email_writing_styles_by_account"] == {"acct-1": "somebody-elses-style"}
    assert answered["still_stored"]["otlp_headers"]["Authorization"] == "Bearer collector-credential"
    assert answered["in_the_backup"] is True
