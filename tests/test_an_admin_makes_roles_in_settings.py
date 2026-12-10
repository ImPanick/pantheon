# SPDX-License-Identifier: AGPL-3.0-or-later
"""`P11-11` — the Roles card: an admin makes, edits, gives and deletes roles
from Settings → Users, without hand-editing `auth.json`.

`P11-02` built the role layer and its four routes (`GET/PUT/DELETE
/api/auth/roles`, `PUT /api/auth/users/{username}/role`) and nothing in the
page called any of them, so a role could only exist if someone typed it into
the file. These tests drive the screen that calls them.

Two halves.

* **The server.** `GET /api/auth/roles` now also says what each privilege is
  when nothing sets it (`privilege_defaults`), which is how the editor knows a
  switch from a count from a list without a copy of the registry, and
  `GET /api/auth/users` says which privileges are a person's own
  (`own_privileges`), which is how the Users panel offers the way back to the
  role. Both through the real routes on a real `AuthManager`.
* **The page.** `static/js/adminRoles.js` under node, in the admin sandbox
  `tests/test_the_admin_panels_that_never_rendered.py` owns (imported, not
  copied: `Law 14`). The catalogue it is fed is built from the real
  `DEFAULT_PRIVILEGES` and `role_limit_ranges()`, so a key added later is in
  these cases with no edit here. What is asserted is what the page sends to
  the server and what it puts in front of the admin.
"""
import json
import shutil

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from test_the_admin_panels_that_never_rendered import _admin, admin_sandbox  # noqa: F401,E402

MB = 1048576
NODE = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")


# ── a real auth store ───────────────────────────────────────────────────────

@pytest.fixture
def auth(tmp_path, monkeypatch):
    """`boss` (admin), `ann` (no role) and `bob` (holds `operator`, with one
    switch set on himself)."""
    from core.auth import AuthManager
    import src.settings as S

    sp = tmp_path / "settings.json"
    sp.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(S, "SETTINGS_FILE", str(sp))
    S._invalidate_caches()

    am = AuthManager(str(tmp_path / "auth.json"))
    assert am.setup("boss", "correct-horse-1")
    assert am.create_user("ann", "correct-horse-1")
    assert am.create_user("bob", "correct-horse-1")
    am.define_role("operator", {"can_run_instance": True, "can_use_browser": True})
    assert am.set_user_role("bob", "operator")
    assert am.set_privileges("bob", {"can_use_browser": False})
    yield am
    S._invalidate_caches()


def _client(am, who="boss") -> TestClient:
    from routes.auth_routes import SESSION_COOKIE, setup_auth_routes
    from tests.helpers.signed_in import with_session_stamp
    app = with_session_stamp(FastAPI(), am)
    app.include_router(setup_auth_routes(am))
    c = TestClient(app)
    c.cookies.set(SESSION_COOKIE, am.create_session_trusted(who))
    return c


def test_the_catalogue_says_what_each_privilege_is_when_unset(auth):
    """The editor draws a three-way switch for a true/false, a number box for
    a count and leaves a list alone. It reads which is which from here."""
    from core.auth import DEFAULT_PRIVILEGES
    r = _client(auth).get("/api/auth/roles")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["privilege_defaults"] == dict(DEFAULT_PRIVILEGES)
    assert sorted(d["privilege_defaults"]) == d["privilege_keys"]
    assert [x["name"] for x in d["roles"]] == ["operator"]


def test_the_users_list_says_which_privileges_are_a_persons_own(auth):
    """`bob` set `can_use_browser` on himself while holding a role that sets it
    too. The list says so, which is what puts "Use role" beside that switch."""
    users = {u["username"]: u for u in _client(auth).get("/api/auth/users").json()["users"]}
    assert users["bob"]["role"] == "operator"
    assert users["bob"]["own_privileges"] == ["can_use_browser"]
    assert users["bob"]["privileges"]["can_use_browser"] is False, "his own setting still wins"
    assert users["ann"]["own_privileges"] == []
    assert users["boss"]["own_privileges"] == [], "an admin has no overrides to undo"


def test_use_role_clears_the_persons_own_setting_and_the_role_decides(auth):
    """What the page's "Use role" sends, through the real route: `null`
    clears, and the role's `True` is the answer again."""
    c = _client(auth)
    r = c.put("/api/auth/users/bob/privileges", json={"can_use_browser": None})
    assert r.status_code == 200, r.text
    users = {u["username"]: u for u in c.get("/api/auth/users").json()["users"]}
    assert users["bob"]["own_privileges"] == []
    assert users["bob"]["privileges"]["can_use_browser"] is True


def test_a_person_never_sees_the_catalogue(auth):
    """The card is an admin's. `require_admin` stays the gate on the route."""
    assert _client(auth, "ann").get("/api/auth/roles").status_code == 403


# ── the page ────────────────────────────────────────────────────────────────

def _catalogue(roles=()):
    from core.auth import DEFAULT_PRIVILEGES
    from src.settings import role_limit_ranges
    ranges = role_limit_ranges()
    return {
        "roles": list(roles),
        "privilege_keys": sorted(DEFAULT_PRIVILEGES),
        "privilege_defaults": {k: DEFAULT_PRIVILEGES[k] for k in sorted(DEFAULT_PRIVILEGES)},
        "limit_keys": sorted(ranges),
        "limit_ranges": {k: list(v) for k, v in sorted(ranges.items())},
    }


_USERS = [
    {"username": "boss", "is_admin": True, "role": None, "privileges": {}, "own_privileges": []},
    {"username": "bob", "is_admin": False, "role": "operator", "privileges": {},
     "own_privileges": ["can_use_browser"]},
]

_OPERATOR = {"name": "operator", "privileges": {"can_use_browser": True, "allowed_models": ["m1"]},
             "limits": {"chat_upload_max_bytes": 5 * MB}}


def _store(catalogue):
    return """
    const sent = [];
    const asked = [];
    uiStub.styledConfirm = async (m) => { asked.push(m); return true; };
    mockAdminFetch((url, opts) => {
      sent.push({ url, method: opts.method || 'GET', body: opts.body ? JSON.parse(opts.body) : null });
      if (url.includes('/api/auth/roles') && (opts.method || 'GET') === 'GET') return res(200, %s);
      if (url.includes('/api/auth/users') && (opts.method || 'GET') === 'GET') return res(200, { users: %s });
      return res(200, { success: true });
    });
    const roles = await import('./adminRoles.js');
    """ % (json.dumps(catalogue), json.dumps(_USERS))


def _press(selector):
    return """
    { const b = byId('adm-roleEditor').querySelector(%s) || byId('adm-roleList').querySelector(%s);
      if (!b) throw new Error('nothing matches ' + %s);
      fire(b, 'click'); }
    """ % (json.dumps(selector), json.dumps(selector), json.dumps(selector))


@NODE
def test_the_card_is_loaded_with_the_panel_and_says_when_there_are_none(admin_sandbox):
    out = _admin(admin_sandbox, _store(_catalogue()) + """
        adminModule._initData();
        await tick();
        console.log(JSON.stringify({ fetched: sent.map((s) => s.url),
          list: readable(byId('adm-roleList')), editor: readable(byId('adm-roleEditor')) }));
    """)
    assert "/api/auth/roles" in out["fetched"]
    assert "No roles yet" in out["list"]
    assert "Start an operator role" in out["list"]
    assert out["editor"] == "", "the editor opens on a press, not on load"


@NODE
def test_an_admin_makes_an_operator_role_with_a_limit_in_mb(admin_sandbox):
    """From the empty state: the operator start fills in `can_run_instance`,
    the admin sets an upload size in MB, and the PUT carries bytes."""
    out = _admin(admin_sandbox, _store(_catalogue()) + """
        adminModule._initData();
        await tick();
        { const b = byId('adm-roleList').querySelector('[data-adm-role-start="operator"]');
          fire(b, 'click'); }
        const ed = byId('adm-roleEditor');
        const name = byId('adm-roleName').value;
        const size = ed.querySelector('input[data-role-key="chat_upload_max_bytes"]');
        size.value = '25';
        fire(byId('adm-roleSave'), 'click');
        await tick();
        const put = sent.find((s) => s.method === 'PUT');
        console.log(JSON.stringify({ name, put, editorHidden: ed.hidden, editor: readable(ed), toasts: uiCalls.toasts }));
    """)
    assert out["name"] == "operator"
    assert out["put"]["url"] == "/api/auth/roles/operator"
    assert out["put"]["body"] == {"overrides": {"can_run_instance": True,
                                                "chat_upload_max_bytes": 25 * MB}}
    assert out["editorHidden"] is True and out["editor"] == "", "closed once saved"
    assert any("Created operator" in t for t in out["toasts"])


@NODE
def test_editing_a_role_sends_on_off_and_not_set_and_keeps_its_model_list(admin_sandbox):
    """Three values per switch. Pressing Not set takes the key out of the role;
    the allowed-models list the editor does not show is kept."""
    out = _admin(admin_sandbox, _store(_catalogue([_OPERATOR])) + """
        adminModule._initData();
        await tick();
        fire(byId('adm-roleList').querySelector('[data-adm-role-edit="operator"]'), 'click');
        const ed = byId('adm-roleEditor');
        const tri = (key, v) => {
          const w = Array.from(ed.querySelectorAll('.adm-tri')).find((n) => n.dataset.roleKey === key);
          fire(Array.from(w.querySelectorAll('.adm-tri-opt')).find((o) => o.dataset.value === v), 'click');
        };
        tri('can_use_browser', '');
        tri('can_use_agent', 'off');
        tri('can_use_research', 'on');
        const nameLocked = byId('adm-roleName').disabled;
        const shown = ed.querySelector('input[data-role-key="chat_upload_max_bytes"]').value;
        fire(byId('adm-roleSave'), 'click');
        await tick();
        console.log(JSON.stringify({ nameLocked, shown, put: sent.find((s) => s.method === 'PUT') }));
    """)
    assert out["nameLocked"] is True
    assert out["shown"] == "5"
    assert out["put"]["url"] == "/api/auth/roles/operator"
    assert out["put"]["body"]["overrides"] == {
        "allowed_models": ["m1"], "can_use_agent": False, "can_use_research": True,
        "chat_upload_max_bytes": 5 * MB,
    }


@NODE
def test_a_limit_below_the_servers_floor_is_said_before_it_is_sent(admin_sandbox):
    out = _admin(admin_sandbox, _store(_catalogue()) + """
        adminModule._initData();
        await tick();
        fire(byId('adm-roleNew'), 'click');
        byId('adm-roleName').value = 'tight';
        byId('adm-roleEditor').querySelector('input[data-role-key="task_concurrency_cap"]').value = '0';
        fire(byId('adm-roleSave'), 'click');
        await tick();
        console.log(JSON.stringify({ puts: sent.filter((s) => s.method === 'PUT').length,
          msg: byId('adm-roleMsg').textContent }));
    """)
    assert out["puts"] == 0
    assert "can't be below 1" in out["msg"]


@NODE
def test_deleting_a_role_names_who_holds_it_first(admin_sandbox):
    out = _admin(admin_sandbox, _store(_catalogue([_OPERATOR])) + """
        adminModule._initData();
        await tick();
        fire(byId('adm-roleList').querySelector('[data-adm-role-delete="operator"]'), 'click');
        await tick();
        console.log(JSON.stringify({ asked, del: sent.find((s) => s.method === 'DELETE') }));
    """)
    assert len(out["asked"]) == 1 and "bob holds it" in out["asked"][0], out["asked"]
    assert out["del"]["url"] == "/api/auth/roles/operator"


@NODE
def test_the_role_picker_gives_a_person_a_role_and_use_role_clears_their_own(admin_sandbox):
    """The picker is markup in the person's panel and its behaviour is
    delegated to the panel, so this drives the panel's own listeners with the
    targets a real change and a real press would carry."""
    out = _admin(admin_sandbox, _store(_catalogue([_OPERATOR])) + """
        await roles.fetchRoles({ fresh: true });
        const markup = roles.rolePickerHtml({ username: 'ann', role: null });
        const panel = document.createElement('div');
        roles.bindRolePanel(panel);
        const select = { dataset: { admUserRole: 'ann', was: '' }, value: 'operator' };
        panel.listeners.change.forEach((f) => f({ target: select }));
        await tick();
        const btn = { dataset: { user: 'bob', admUseRole: 'can_use_browser' }, disabled: false };
        panel.listeners.click.forEach((f) => f({ target: { closest: () => btn }, stopPropagation() {} }));
        await tick();
        console.log(JSON.stringify({ markup, puts: sent.filter((s) => s.method === 'PUT') }));
    """)
    assert 'data-adm-user-role="ann"' in out["markup"]
    assert '<option value="operator">operator</option>' in out["markup"]
    assert out["puts"] == [
        {"url": "/api/auth/users/ann/role", "method": "PUT", "body": {"role": "operator"}},
        {"url": "/api/auth/users/bob/privileges", "method": "PUT", "body": {"can_use_browser": None}},
    ]
