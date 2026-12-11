# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2515` — a person's profile has a door.

2026-10-31 built `GET`/`PUT /api/auth/profile`, `POST`/`DELETE
/api/auth/profile/avatar` and `GET /api/auth/avatar/{username}`, and
`GET /api/auth/status` has carried `display_name` and `has_avatar` since.
Nothing under `static/` called any of it, so the sidebar drew the username's
first letter whatever was stored. Driven twice:

  * the real app (`tests/helpers/gated_app.py`): each person reads and writes
    only their own profile, a bad email is refused with a sentence, a picture is
    kept and served to another signed-in person, and a removed one is gone;
  * the card and the painter (`static/js/profileCard.js`) under node: the card
    fills from the profile and saves the four fields, a wrong file is named
    before it is sent, and an uploaded picture shows in the sidebar, the
    Account card and the Profile card at once.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.helpers.gated_app import gated_app_probe

ROOT = Path(__file__).resolve().parent.parent

_PNG = ("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
        "1f15c4890000000d49444154789c6360000002000001e221bc330000000049454e44ae426082")

_PROBE = r'''
admin, member = client(ADMIN), client(MEMBER)
png = bytes.fromhex(%(png)r)

RESULT["put"] = member.put("/api/auth/profile", json={
    "display_name": "  Bob   Builder ", "email": "bob@example.com", "phone": "+1 907 555 0100",
    "bio": "Fixes things."}).status_code
RESULT["mine"] = member.get("/api/auth/profile").json()
RESULT["admins"] = admin.get("/api/auth/profile").json()
RESULT["bad_email"] = [member.put("/api/auth/profile", json={"email": "not an address"}).status_code,
                       member.put("/api/auth/profile", json={"email": "not an address"}).json().get("detail")]
status = member.get("/api/auth/status").json()
RESULT["status"] = [status.get("display_name"), status.get("has_avatar")]

RESULT["not_a_picture"] = member.post("/api/auth/profile/avatar",
                                      files={"file": ("x.png", b"plain text", "image/png")}).status_code
up = member.post("/api/auth/profile/avatar", files={"file": ("me.png", png, "image/png")})
RESULT["upload"] = up.status_code
seen = admin.get(f"/api/auth/avatar/{MEMBER}")
RESULT["seen_by_admin"] = [seen.status_code, seen.headers.get("content-type"), seen.content == png]
RESULT["status_after"] = member.get("/api/auth/status").json().get("has_avatar")
RESULT["removed"] = member.delete("/api/auth/profile/avatar").status_code
RESULT["gone"] = admin.get(f"/api/auth/avatar/{MEMBER}").status_code
'''


@pytest.fixture(scope="module")
def probe(tmp_path_factory):
    return gated_app_probe(tmp_path_factory.mktemp("b2515-profile"), _PROBE % {"png": _PNG})


def test_a_person_writes_their_own_profile_and_nobody_elses(probe):
    assert probe["put"] == 200
    mine = probe["mine"]
    assert mine["display_name"] == "Bob Builder"       # spaces folded, as `clean_profile` does
    assert mine["email"] == "bob@example.com"
    assert mine["bio"] == "Fixes things."
    assert probe["admins"]["display_name"] == ""        # the admin's own, untouched
    assert probe["status"] == ["Bob Builder", False]


def test_a_bad_email_is_refused_with_a_sentence(probe):
    status, detail = probe["bad_email"]
    assert status == 400
    assert "Email does not look like an address" in detail


def test_a_picture_is_kept_shown_to_others_and_removable(probe):
    assert probe["not_a_picture"] == 415
    assert probe["upload"] == 200
    status, kind, same = probe["seen_by_admin"]
    assert status == 200 and kind == "image/png" and same
    assert probe["status_after"] is True
    assert probe["removed"] == 200
    assert probe["gone"] == 404


# ── the card ────────────────────────────────────────────────────────────────

_CASE = """
import { installDom } from './dom.js';
const document = installDom();
globalThis.FormData = class { constructor() { this.parts = []; } append(k, v, n) { this.parts.push([k, n]); } };
const calls = [];
let profile = { username: 'bob', display_name: '', email: '', phone: '', bio: '', avatar: '' };
globalThis.fetch = async (url, init = {}) => {
  const method = init.method || 'GET';
  calls.push([method, url, init.body instanceof FormData ? init.body.parts : (init.body ? JSON.parse(init.body) : null)]);
  const ok = (body) => ({ ok: true, status: 200, json: async () => body });
  if (url === '/api/auth/profile' && method === 'GET') return ok(profile);
  if (url === '/api/auth/profile' && method === 'PUT') {
    const b = JSON.parse(init.body);
    if (b.email && !b.email.includes('@'))
      return { ok: false, status: 400, json: async () => ({ detail: 'Email does not look like an address (name@example.com)' }) };
    profile = { ...profile, ...b }; return ok({ ok: true, ...profile });
  }
  if (url === '/api/auth/profile/avatar' && method === 'POST') { profile.avatar = 'abc123.png'; return ok({ ok: true, avatar: 'abc123.png' }); }
  if (url === '/api/auth/profile/avatar' && method === 'DELETE') { profile.avatar = ''; return ok({ ok: true }); }
  throw new Error('unexpected ' + method + ' ' + url);
};
const mk = (tag, id) => { const n = document.body.appendChild(document.createElement(tag)); n.setAttribute('id', id); return n; };
mk('div', 'settings-profile-card');
for (const id of ['user-bar-avatar', 'settings-account-avatar', 'settings-profile-picture']) mk('div', id);
mk('span', 'user-bar-name').textContent = 'b•••@••••.com';
mk('div', 'settings-account-username').textContent = 'bob';
for (const id of ['settings-profile-name', 'settings-profile-email', 'settings-profile-phone', 'settings-profile-bio', 'settings-profile-file']) mk('input', id);
for (const id of ['settings-profile-save', 'settings-profile-remove', 'settings-profile-pick']) mk('button', id);
mk('span', 'settings-profile-msg');
const card = await import('./profileCard.js');
card.noteStatus({ username: 'bob', display_name: '', has_avatar: false });
await card.initProfile();
const spots = () => ['user-bar-avatar', 'settings-account-avatar', 'settings-profile-picture'].map((id) => {
  const n = document.getElementById(id);
  const img = n.childNodes.find((c) => c.tagName === 'IMG');
  return img ? img.src : n.textContent;
});
const out = { first: spots(), removeHidden: document.getElementById('settings-profile-remove').hidden };
const msg = () => document.getElementById('settings-profile-msg').textContent;
%(then)s
out.spots = spots();
out.msg = msg();
out.bar = document.getElementById('user-bar-name').textContent;
out.account = document.getElementById('settings-account-username').textContent;
out.calls = calls;
console.log(JSON.stringify(out));
"""


def _drive(tmp_path, then=""):
    if not shutil.which("node"):
        pytest.skip("node binary not on PATH")
    from test_tool_effect_surfaces_js import _DOM

    (tmp_path / "dom.js").write_text(_DOM)
    shutil.copy(ROOT / "static" / "js" / "profileCard.js", tmp_path / "profileCard.js")
    (tmp_path / "case.mjs").write_text(_CASE % {"then": then})
    out = subprocess.run(["node", str(tmp_path / "case.mjs")], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_with_no_picture_every_spot_shows_the_first_letter(tmp_path):
    out = _drive(tmp_path)
    assert out["first"] == ["B", "B", "B"]
    assert out["removeHidden"] is True
    assert out["bar"] == "b•••@••••.com"          # a masked username is left alone


def test_the_four_fields_save_and_the_chosen_name_shows(tmp_path):
    out = _drive(tmp_path, """
document.getElementById('settings-profile-name').value = 'Bob Builder';
document.getElementById('settings-profile-email').value = 'bob@example.com';
document.getElementById('settings-profile-bio').value = 'Fixes things.';
await card.saveProfile();
""")
    put = [c for c in out["calls"] if c[0] == "PUT"]
    assert put == [["PUT", "/api/auth/profile",
                    {"display_name": "Bob Builder", "email": "bob@example.com", "phone": "", "bio": "Fixes things."}]]
    assert out["msg"] == "Saved."
    assert out["bar"] == "Bob Builder"
    assert out["account"] == "Bob Builder (bob)"
    assert out["spots"] == ["B", "B", "B"]


def test_a_refused_save_says_the_servers_sentence(tmp_path):
    out = _drive(tmp_path, """
document.getElementById('settings-profile-email').value = 'nope';
await card.saveProfile();
""")
    assert out["msg"] == "Not saved: Email does not look like an address (name@example.com)"


def test_a_wrong_file_is_named_before_it_is_sent(tmp_path):
    out = _drive(tmp_path, """
await card.uploadPicture({ name: 'notes.pdf', type: 'application/pdf', size: 1000 });
out.kind = msg();
await card.uploadPicture({ name: 'huge.png', type: 'image/png', size: 3 * 1024 * 1024 });
""")
    assert out["kind"] == "The picture must be a PNG, JPEG, GIF or WebP image."
    assert out["msg"] == "The picture is larger than 2 MB."
    assert not any(c[0] == "POST" for c in out["calls"])


def test_an_uploaded_picture_shows_everywhere_and_comes_off_again(tmp_path):
    out = _drive(tmp_path, """
await card.uploadPicture({ name: 'me.png', type: 'image/png', size: 2048 });
out.withPicture = spots();
out.removeShown = !document.getElementById('settings-profile-remove').hidden;
await card.removePicture();
""")
    assert ["POST", "/api/auth/profile/avatar", [["file", "me.png"]]] in out["calls"]
    assert out["withPicture"] == ["/api/auth/avatar/bob?v=abc123.png"] * 3
    assert out["removeShown"] is True
    assert out["spots"] == ["B", "B", "B"]
    assert out["msg"] == "Picture removed."


def test_the_card_is_on_the_account_tab_and_the_sidebar_is_painted():
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    assert 'id="settings-profile-card"' in html
    assert html.index('id="settings-profile-card"') > html.index('data-settings-panel="account"')
    app = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    assert "noteProfileStatus(d);" in app
    settings = (ROOT / "static" / "js" / "settings.js").read_text(encoding="utf-8")
    assert "initProfile();" in settings
