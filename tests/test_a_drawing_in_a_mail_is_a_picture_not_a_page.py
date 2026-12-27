# SPDX-License-Identifier: AGPL-3.0-or-later
"""A mail's inline picture is shown in the mail and never opened as a page.

`GET /api/email/inline-image/{uid}` is the one route that serves a sender's
bytes inline with the type the sender chose (`FORBIDDEN.md` Part 2). An
`image/…+xml` part, an SVG among them, is a picture in an `<img>` and a whole
document when its address is opened, so opened it is a download. A photo keeps
opening as it did.
"""

import pytest

from tests.test_a_mail_attachment_keeps_its_name_on_the_way_out import _raw_mail, mailbox  # noqa: F401

_SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><rect width="1" height="1"/></svg>'


@pytest.mark.parametrize("ctype", ["image/svg+xml", "image/x-drawing+xml", "IMAGE/SVG+XML"])
def test_a_drawing_opened_on_its_own_is_a_download(mailbox, ctype):  # noqa: F811
    client, messages, _sent, _dirs = mailbox
    messages["8"] = _raw_mail("logo.svg", _SVG, ctype=ctype, disposition="inline", cid="logo@x")
    r = client.get("/api/email/inline-image/8", params={"cid": "logo@x"})
    assert r.status_code == 200, r.text
    assert r.content == _SVG, "the mail still shows it"
    assert r.headers["content-type"].startswith("image/")
    assert r.headers["content-disposition"].startswith('attachment; filename="logo.svg"')


def test_a_photo_opens_as_it_did(mailbox):  # noqa: F811
    client, messages, _sent, _dirs = mailbox
    messages["8"] = _raw_mail("a.png", b"\x89PNG\r\n\x1a\nx", ctype="image/png", disposition="inline", cid="a@x")
    r = client.get("/api/email/inline-image/8", params={"cid": "a@x"})
    assert r.headers["content-disposition"] == 'inline; filename="a.png"'
