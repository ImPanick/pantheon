# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2552` — profiles say who someone is, and each part is shown only as far as
its person and the admin agree.

Team collaboration plan, phase 1 (the owner, 2026-12-11: *"This also will
entail expanding the User Profiles - to include names etc… More identifiable
areas for users."*). Driven three ways:

  * the rules (`src/profiles.py`): visibility held to the admin's widest, a
    card that carries only what the viewer may see, and the names an
    organization's sign-in supplies;
  * the account store (`core/auth.py`) and single sign-on (`src/sso.py`):
    a required field can't be cleared, a field the sign-in supplied is locked
    and refilled at each sign-in, and the display name is the person's own;
  * the real app (`tests/helpers/gated_app.py`): the directory answers each
    person with what they may see, an admin can turn it off and set the rules,
    and a picture shown to admins only is not served to anyone else;
  * the pickers under node: typing in a share box asks the directory and
    offers usernames labelled with names, and stops asking when it is off.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from core import auth as A
from src import profiles, sso
from tests.helpers.gated_app import gated_app_probe

ROOT = Path(__file__).resolve().parent.parent


# ── the rules ───────────────────────────────────────────────────────────────

def test_a_field_is_shown_no_wider_than_the_admin_allows():
    stored = {"visibility": {"phone": "everyone", "email": "me"}}
    policy = profiles.clean_policy({"widest": {"phone": "admins"}})
    vis = profiles.effective_visibility(stored, policy)
    assert vis["phone"] == "admins"          # the person chose wider; the admin's limit holds
    assert vis["email"] == "me"              # narrower than allowed stands
    assert vis["title"] == "everyone"        # untouched fields take the defaults
    assert vis["display_name"] == "everyone"


def test_a_card_carries_only_what_the_viewer_may_see():
    row = {"id": "acc-1", "profile": {"display_name": "Bo", "first_name": "Bo", "phone": "+1 907 555 0100",
                                      "email": "bo@example.com", "title": "Engineer", "avatar": "x.png",
                                      "visibility": {"title": "me"}}}
    policy = profiles.policy_of({})
    other = profiles.card("bo", row, viewer="cy", viewer_is_admin=False, policy=policy)
    assert other == {"username": "bo", "display_name": "Bo", "first_name": "Bo", "has_avatar": True}
    admin = profiles.card("bo", row, viewer="ada", viewer_is_admin=True, policy=policy)
    assert admin["phone"] and admin["email"] and admin["id"] == "acc-1"
    assert "title" not in admin                # "only me" is only them
    own = profiles.card("bo", row, viewer="bo", viewer_is_admin=False, policy=policy)
    assert own["title"] == "Engineer"


def test_the_directory_searches_only_what_the_viewer_may_see():
    users = {"bo": {"profile": {"display_name": "Bo", "department": "Platform",
                                "phone": "555 0100"}},
             "cy": {"profile": {"display_name": "Cy", "department": "Legal"}}}
    policy = profiles.policy_of({})
    found = profiles.directory(users, viewer="dee", viewer_is_admin=False, policy=policy, query="platform")
    assert [p["username"] for p in found] == ["bo"]
    # The phone is admins-only, so it can't be searched for by anyone else.
    assert profiles.directory(users, viewer="dee", viewer_is_admin=False, policy=policy, query="0100") == []


def test_a_bad_policy_is_refused_with_a_sentence():
    with pytest.raises(ValueError, match="Only first name"):
        profiles.clean_policy({"required": ["phone"]})
    with pytest.raises(ValueError, match="everyone, groups, admins or me"):
        profiles.clean_policy({"widest": {"email": "the world"}})
    with pytest.raises(ValueError, match="install"):
        profiles.clean_policy({"directory": "public"})


def test_the_names_a_sign_in_supplies():
    oidc = profiles.from_sign_in({"given_name": "Ada", "family_name": "Lovelace", "email": "ada@corp.example",
                                  "email_verified": False, "name": "Ada L."}, "oidc")
    assert oidc == {"first_name": "Ada", "last_name": "Lovelace", "display_name": "Ada L."}
    saml = profiles.from_sign_in({"givenName": ["Bo"], "sn": "Diddley", "mail": "bo@corp.example"}, "saml")
    assert saml == {"first_name": "Bo", "last_name": "Diddley", "email": "bo@corp.example"}


# ── the account store and single sign-on ────────────────────────────────────

@pytest.fixture
def accounts(tmp_path):
    mgr = A.AuthManager(str(tmp_path / "auth.json"))
    assert mgr.setup("ada", "correct horse battery staple")
    assert mgr.create_user("bob", "correct horse battery staple")
    return mgr


def test_a_person_chooses_who_sees_each_field(accounts):
    prof = accounts.update_profile("bob", {"first_name": "Bob", "phone": "+1 907 555 0100"},
                                   {"phone": "me", "first_name": "groups"})
    shown = {f["name"]: f["visibility"] for f in prof["fields"]}
    assert shown["phone"] == "me" and shown["first_name"] == "groups"
    with pytest.raises(ValueError, match="no profile field"):
        accounts.update_profile("bob", {}, {"password": "everyone"})
    with pytest.raises(ValueError, match="Time zone is a name"):
        accounts.update_profile("bob", {"time_zone": "Mars/Olympus"})
    assert accounts.update_profile("bob", {"time_zone": "America/Anchorage"})["time_zone"] == "America/Anchorage"


def test_a_required_field_cannot_be_cleared_and_an_empty_one_is_asked_for(accounts):
    accounts.set_profile_policy({"required": ["first_name", "title"]})
    accounts.update_profile("bob", {"first_name": "Bob"})
    with pytest.raises(ValueError, match="First name is required"):
        accounts.update_profile("bob", {"first_name": ""})
    assert accounts.get_profile("bob")["missing"] == ["title"]


def test_a_sign_in_fills_and_locks_names_and_leaves_the_display_name_theirs(accounts):
    accounts.update_profile("bob", {"display_name": "Bobby"})
    filled = sso.fill_profile(accounts, "bob", {"given_name": "Robert", "family_name": "Tables",
                                                "email": "not an address", "name": "Robert T."}, "oidc")
    assert filled == ["first_name", "last_name"]     # the bad address is left out, the sign-in goes on
    prof = accounts.get_profile("bob")
    assert (prof["first_name"], prof["last_name"], prof["display_name"]) == ("Robert", "Tables", "Bobby")
    locked = {f["name"] for f in prof["fields"] if f["locked"]}
    assert locked == {"first_name", "last_name"}
    with pytest.raises(ValueError, match="organization's sign-in"):
        accounts.update_profile("bob", {"first_name": "Rob"})
    accounts.update_profile("bob", {"first_name": "Robert", "title": "DBA"})   # unchanged is fine
    # The next sign-in stops supplying a surname: it is theirs to change again.
    sso.fill_profile(accounts, "bob", {"given_name": "Robert"}, "oidc")
    assert accounts.update_profile("bob", {"last_name": "Droptables"})["last_name"] == "Droptables"


def test_a_new_sso_account_takes_the_display_name_it_is_given(accounts):
    sso.fill_profile(accounts, "ada", {"givenName": "Ada", "displayName": "Ada Lovelace"}, "saml")
    assert accounts.get_profile("ada")["display_name"] == "Ada Lovelace"


def test_the_sign_in_route_fills_the_profile():
    src = (ROOT / "routes" / "auth_routes.py").read_text(encoding="utf-8")
    start = src.index("username, made = await asyncio.to_thread(sso.resolve,")
    assert "sso.fill_profile, auth_manager, username, claims, kind" in src[start:start + 1200]


# ── the real app ────────────────────────────────────────────────────────────

_PNG = ("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
        "1f15c4890000000d49444154789c6360000002000001e221bc330000000049454e44ae426082")

_PROBE = r'''
admin, member = client(ADMIN), client(MEMBER)
RESULT["put"] = member.put("/api/auth/profile", json={
    "display_name": "Bob Builder", "title": "Site lead", "department": "Builds",
    "phone": "+1 907 555 0100", "email": "bob@example.com",
    "visibility": {"email": "everyone", "phone": "me"}}).json()
RESULT["admin_put"] = admin.put("/api/auth/profile", json={
    "display_name": "Ada", "phone": "+1 907 555 0199", "title": "Owner"}).status_code
RESULT["member_sees"] = member.get("/api/people").json()
RESULT["admin_sees"] = admin.get("/api/people", params={"q": "builds"}).json()
RESULT["member_policy_read"] = member.get("/api/auth/profile-policy").status_code
RESULT["member_policy_write"] = member.put("/api/auth/profile-policy", json={"directory": "off"}).status_code
RESULT["policy"] = admin.put("/api/auth/profile-policy", json={
    "required": ["title"], "widest": {"email": "groups"}, "directory": "off"}).json()
RESULT["off_member"] = [member.get("/api/people").status_code, member.get("/api/people").json().get("detail")]
RESULT["off_admin"] = admin.get("/api/people").status_code
RESULT["clear_required"] = member.put("/api/auth/profile", json={"title": ""}).status_code
RESULT["email_narrowed"] = [f["visibility"] for f in member.get("/api/auth/profile").json()["fields"]
                            if f["name"] == "email"]
png = bytes.fromhex(%(png)r)
admin.post("/api/auth/profile/avatar", files={"file": ("me.png", png, "image/png")})
admin.put("/api/auth/profile", json={"visibility": {"avatar": "admins"}})
RESULT["picture"] = [member.get(f"/api/auth/avatar/{ADMIN}").status_code,
                     admin.get(f"/api/auth/avatar/{ADMIN}").status_code]
'''


@pytest.fixture(scope="module")
def probe(tmp_path_factory):
    return gated_app_probe(tmp_path_factory.mktemp("b2518-people"), _PROBE % {"png": _PNG})


def test_the_directory_answers_each_person_with_what_they_may_see(probe):
    assert probe["put"]["title"] == "Site lead"
    people = {p["username"]: p for p in probe["member_sees"]["people"]}
    assert people["ada"] == {"username": "ada", "display_name": "Ada", "title": "Owner",
                              "has_avatar": False}   # phone is admins-only
    assert people["bob"]["phone"] == "+1 907 555 0100"     # their own card is whole
    found = probe["admin_sees"]["people"]
    assert [p["username"] for p in found] == ["bob"]
    assert found[0]["email"] == "bob@example.com" and "phone" not in found[0]   # "only me" holds for admins too


def test_only_an_admin_sets_the_rules_and_can_turn_the_directory_off(probe):
    assert probe["member_policy_read"] == 403 and probe["member_policy_write"] == 403
    assert probe["policy"]["directory"] == "off" and probe["policy"]["required"] == ["title"]
    status, detail = probe["off_member"]
    assert status == 403 and "Type the person's username" in detail
    assert probe["off_admin"] == 200
    assert probe["clear_required"] == 400
    assert probe["email_narrowed"] == ["groups"]


def test_a_picture_shown_to_admins_only_is_not_served_to_others(probe):
    assert probe["picture"] == [404, 200]


# ── the pickers ─────────────────────────────────────────────────────────────

_CASE = """
import { installDom } from './dom.js';
const document = installDom();
let answer = { status: 200, body: { people: [
  { username: 'bob', display_name: 'Bob Builder', title: 'Site lead', department: 'Builds' },
  { username: 'cy', display_name: '' } ] } };
const asked = [];
globalThis.fetch = async (url) => { asked.push(url); return { ok: answer.status === 200, status: answer.status, json: async () => answer.body }; };
const { offerPeople, personLabel } = await import('./peoplePicker.js');
const input = document.body.appendChild(document.createElement('input'));
offerPeople(input);
offerPeople(input);
input.value = 'bu';
for (const fn of input.listeners?.focus || []) await fn();
await new Promise((r) => setTimeout(r, 10));
const list = document.body.childNodes.find((n) => n.tagName === 'DATALIST');
const out = {
  list: input.attrs.list === list.id,
  options: list.childNodes.map((o) => [o.value, o.textContent]),
  asked: [...asked],
  label: personLabel({ username: 'dee', first_name: 'Dee', last_name: 'Dee' }),
};
answer = { status: 403, body: { detail: 'off' } };
input.value = 'x';
for (const fn of input.listeners?.focus || []) await fn();
input.value = 'xy';
for (const fn of input.listeners?.focus || []) await fn();
out.afterOff = asked.length;
console.log(JSON.stringify(out));
"""


def test_a_share_box_offers_people_by_name_and_stops_when_the_directory_is_off(tmp_path):
    if not shutil.which("node"):
        pytest.skip("node binary not on PATH")
    from test_tool_effect_surfaces_js import _DOM

    (tmp_path / "dom.js").write_text(_DOM)
    shutil.copy(ROOT / "static" / "js" / "peoplePicker.js", tmp_path / "peoplePicker.js")
    (tmp_path / "case.mjs").write_text(_CASE)
    run = subprocess.run(["node", str(tmp_path / "case.mjs")], capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr
    out = json.loads(run.stdout.strip().splitlines()[-1])
    assert out["list"] is True
    assert out["options"] == [["bob", "Bob Builder · Site lead, Builds"], ["cy", "cy"]]
    assert out["asked"] == ["/api/people?q=bu&limit=12"]   # asked once, though offered twice
    assert out["label"] == "Dee Dee"
    assert out["afterOff"] == 2                            # one refusal, then no more asking


def test_every_share_box_and_the_settings_cards_are_wired():
    js = ROOT / "static" / "js"
    assert "offerPeople(n);" in (js / "boardsView.js").read_text(encoding="utf-8")
    assert "offerPeople(name);" in (js / "design" / "collab.js").read_text(encoding="utf-8")
    assert "offerPeople(panel.querySelector('.note-share-name'));" in (js / "notes.js").read_text(encoding="utf-8")
    admin = (js / "admin.js").read_text(encoding="utf-8")
    assert "initProfilePolicy," in admin and "loadProfilePolicy();" in admin
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    for field, iid in {"first_name": "settings-profile-first", "title": "settings-profile-title",
                       "time_zone": "settings-profile-tz", "skills": "settings-profile-skills"}.items():
        assert f'id="{iid}"' in html and f'id="settings-profile-vis-{field}"' in html
    assert 'id="adm-profilePolicyCard"' in html
    assert html.index('id="adm-profilePolicyCard"') > html.index('data-settings-panel="users"')
