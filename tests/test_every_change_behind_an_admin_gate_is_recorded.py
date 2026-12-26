# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2745`, `B2746`: what an admin changes leaves a row, whichever route it is.

Settings, wipes, tokens, providers, webhooks and backups were changed with no
record of who did it. Driven through the real app with an admin, a member, an
API token and the assistant's own loopback (`tests/helpers/gated_app.py`).
"""
from __future__ import annotations

import asyncio
import json

import pytest
from fastapi import APIRouter, FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import core.database as cdb
from tests.helpers.gated_app import gated_app_probe
from tests.helpers.signed_in import ADMIN, MEMBER

_PROBE = r'''
import re
from core.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_TOKEN
from src.events import audit_trail

admin, member = client(ADMIN), client(MEMBER)
STATUS = {}
seen = 0

def step(name, response):
    """What the request left behind, by name."""
    global seen
    rows = [r for r in reversed(audit_trail(limit=1000)) if r["id"] > seen]
    seen = max([seen] + [r["id"] for r in rows])
    RESULT[name] = {"status": response.status_code, "rows": rows}
    return response

step("settings", admin.post("/api/auth/settings", json={
    "server_alert_goals": "critical", "brave_api_key": "SECRET-BRAVE",
    "app_public_url": "https://pan.example.lan/?t=SECRET-URL", "auth_login_rate_limit": 9}))
step("nothing_changed", admin.post("/api/auth/settings", json={"server_alert_goals": "critical"}))
step("features", admin.post("/api/auth/features", json={"theme": False}))
step("member_refused", member.post("/api/auth/settings", json={"server_alert_goals": "off"}))
made = step("token_made", admin.post("/api/tokens", data={"name": "ci", "scopes": "chat"})).json()
step("token_revoked", admin.delete(f"/api/tokens/{made['id']}"))
step("wipe", admin.delete("/api/admin/wipe/notes"))
step("export", admin.get("/api/export"))
step("read", admin.get("/api/auth/users"))
step("bad_request", admin.post("/api/webhooks", data={"name": "", "url": "nonsense", "events": "x"}))
step("own_row", admin.post("/api/auth/users", json={"username": "carol", "password": "password12345"}))
step("typing", admin.post("/api/auth/networks/check", json={"networks": []}))
step("typing_refused", member.post("/api/auth/networks/check", json={"networks": []}))
step("member_own", member.get("/api/sessions"))

loop = TestClient(app_module.app, client=("127.0.0.1", 5000))
def as_assistant(who):
    return {INTERNAL_TOOL_HEADER: INTERNAL_TOOL_TOKEN, **({"X-Pantheon-Owner": who} if who else {})}
step("assistant", loop.post("/api/auth/settings", json={"server_alert_goals": "off"}, headers=as_assistant(ADMIN)))
step("assistant_member", loop.post("/api/auth/settings", json={"server_alert_goals": "warning"},
                                   headers=as_assistant(MEMBER)))
step("pantheon_itself", loop.post("/api/auth/settings", json={"server_alert_goals": "warning"},
                                  headers=as_assistant(None)))
# A browser that sends the header without the token is still a browser.
step("pretender", admin.post("/api/auth/settings", json={"server_alert_goals": "off"},
                             headers={INTERNAL_TOOL_HEADER: "guess"}))
tok = admin.post("/api/tokens", data={"name": "ci2", "scopes": "chat"}).json()
step("made_ci2", admin.get("/api/version"))
step("by_token", client(None).post("/api/auth/settings", json={"server_alert_goals": "critical"},
                                   headers={"Authorization": f"Bearer {tok['token']}"}))
RESULT["token_id"], RESULT["token_id2"] = made["id"], tok["id"]
step("rename", admin.put("/api/auth/users/carol/rename", json={"username": "caroline"}))

RESULT["trail"] = [admin.get("/api/admin/audit/trail?limit=5").status_code,
                   member.get("/api/admin/audit/trail").status_code,
                   client(None).get("/api/admin/audit/trail").status_code]
RESULT["filtered"] = admin.get("/api/admin/audit/trail", params={
    "kinds": "admin_audit", "outcome": "failures", "party": MEMBER.upper()}).json()["rows"]
RESULT["bad_kind"] = admin.get("/api/admin/audit/trail?kinds=events").status_code
csv = admin.get("/api/admin/audit/trail.csv")
RESULT["csv"] = [csv.status_code, csv.headers["x-audit-chain"], csv.text]
RESULT["health"] = admin.get("/api/admin/audit/health").json()

from core.database import SessionLocal, Event
db = SessionLocal()
RESULT["raw"] = "\n".join(f"{e.name} {e.owner} {e.detail}" for e in db.query(Event).all())
db.close()
'''


@pytest.fixture(scope="module")
def probe(tmp_path_factory):
    return gated_app_probe(tmp_path_factory.mktemp("b2745"), _PROBE)


def _only(probe, name):
    rows = probe[name]["rows"]
    assert len(rows) == 1, (name, rows)
    return rows[0]


def test_a_settings_save_names_its_keys_and_who(probe):
    assert probe["settings"]["status"] == 200
    change, request = probe["settings"]["rows"]
    assert change["action"] == "settings_change" and change["actor"] == ADMIN
    assert {c["setting"] for c in change["detail"]["changes"]} == {
        "server_alert_goals", "brave_api_key", "app_public_url", "auth_login_rate_limit"}
    shown = {c["setting"]: (c["from"], c["to"]) for c in change["detail"]["changes"] if "to" in c}
    assert shown == {"server_alert_goals": ("off", "critical"), "auth_login_rate_limit": (None, 9)}
    assert request["action"] == "POST /api/auth/settings"
    assert request["detail"]["request"] == change["detail"]["request"]


def test_a_save_that_changes_nothing_says_only_that_it_was_asked(probe):
    assert _only(probe, "nothing_changed")["action"] == "POST /api/auth/settings"


def test_a_feature_switched_off_is_named(probe):
    change = probe["features"]["rows"][0]
    assert change["detail"]["store"] == "features"
    assert change["detail"]["changes"] == [{"setting": "theme", "from": True, "to": False}]


def test_no_secret_address_or_password_is_in_the_table(probe):
    for secret in ("SECRET-BRAVE", "SECRET-URL", "password12345"):
        assert secret not in probe["raw"]


def test_a_refused_change_is_recorded_as_one(probe):
    assert probe["member_refused"]["status"] == 403
    row = _only(probe, "member_refused")
    assert (row["actor"], row["outcome"]) == (MEMBER, "refused")


def test_a_token_made_and_revoked_is_named_by_its_id(probe):
    made, gone = _only(probe, "token_made"), _only(probe, "token_revoked")
    assert f"token_id={probe['token_id']}" in made["detail"]["ids"]
    assert "scopes=chat" in made["detail"]["ids"]
    assert gone["action"] == "DELETE /api/tokens/{token_id}"
    assert gone["detail"]["ids"] == [f"token_id={probe['token_id']}"]


def test_a_wipe_says_what_was_wiped(probe):
    row = _only(probe, "wipe")
    assert row["action"] == "DELETE /api/admin/wipe/{kind}" and row["detail"]["ids"] == ["kind=notes"]


def test_taking_a_backup_is_recorded_and_reading_a_page_is_not(probe):
    assert _only(probe, "export")["action"] == "GET /api/export"
    assert probe["read"] == {"status": 200, "rows": []}
    assert probe["member_own"]["rows"] == []


def test_a_change_that_failed_says_so(probe):
    assert 400 <= probe["bad_request"]["status"] < 500
    assert _only(probe, "bad_request")["outcome"] == "error"


def test_a_handler_with_its_own_row_is_not_recorded_twice(probe):
    row = _only(probe, "own_row")
    assert (row["kind"], row["action"], row["subject"]) == ("auth", "user_create", "carol")


def test_what_is_asked_while_typing_is_left_out_unless_refused(probe):
    assert probe["typing"] == {"status": 200, "rows": []}
    assert _only(probe, "typing_refused")["outcome"] == "refused"


def test_it_says_whether_a_person_their_assistant_or_a_token_did_it(probe):
    def via(name):
        row = probe[name]["rows"][-1]
        return row["actor"], row["detail"]["via"], row["outcome"]
    assert via("settings") == (ADMIN, "browser", "ok")
    assert via("assistant") == (ADMIN, "assistant", "ok")
    assert probe["assistant"]["rows"][0]["detail"]["via"] == "assistant"
    assert via("assistant_member") == (MEMBER, "assistant", "refused")
    assert via("pantheon_itself") == ("system", "assistant", "ok")
    assert via("pretender") == (ADMIN, "browser", "ok")
    assert via("by_token") == (ADMIN, "token", "refused")
    assert probe["by_token"]["rows"][-1]["detail"]["with"] == probe["token_id2"]


def test_a_rename_names_both_names(probe):
    row = _only(probe, "rename")
    assert (row["action"], row["subject"], row["detail"]["to"]) == ("user_rename", "carol", "caroline")


def test_the_page_is_an_admins_and_reads_filters_and_downloads(probe):
    assert probe["trail"] == [200, 403, 401]
    assert probe["bad_kind"] == 400
    assert probe["filtered"] and all(r["actor"] == MEMBER and r["outcome"] == "refused"
                                     for r in probe["filtered"])
    status, chains, text = probe["csv"]
    assert status == 200 and "auth intact" in chains and "admin_audit intact" in chains
    assert text.splitlines()[0].startswith("id,ts,kind,action") and "settings_change" in text
    assert all(c["ok"] for c in probe["health"]["chains"].values())
    assert probe["health"]["chains"]["admin_audit"]["checked"] > 10
    assert probe["health"]["kept_days"]["admin_audit"] == 2190


# ── the assistant's own admin tools, and Pantheon on its own ────────────────

@pytest.fixture
def db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'tools.db'}")
    cdb.Base.metadata.create_all(engine)
    make = sessionmaker(bind=engine)
    monkeypatch.setattr(cdb, "SessionLocal", make)
    from src import settings
    monkeypatch.setattr(settings, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    settings._invalidate_caches()
    yield make
    settings._invalidate_caches()
    engine.dispose()


def _trail():
    from src.events import audit_trail
    return list(reversed(audit_trail(kinds=["admin_audit"])))


async def _tool(monkeypatch, admin, name, args):
    from src import tool_execution as te
    from src.agent_tools import ToolBlock
    monkeypatch.setattr(te, "_owner_is_admin", lambda owner: admin)
    from src import audit_context
    out = await te.execute_tool_block(ToolBlock(name, json.dumps(args)), owner="ada",
                                      security_context=te.NO_TOOL_SECURITY_CONTEXT)
    if audit_context._running:
        await asyncio.gather(*audit_context._running)
    return out


def test_the_assistants_settings_tool_goes_through_the_same_place(db, monkeypatch):
    asyncio.run(_tool(monkeypatch, True, "manage_settings",
                      {"action": "set", "key": "image_quality", "value": "high"}))
    rows = _trail()
    change = next(r for r in rows if r["action"] == "settings_change")
    assert change["actor"] == "ada" and change["detail"]["via"] == "assistant"
    assert change["detail"]["changes"] == [{"setting": "image_quality", "from": "medium", "to": "high"}]
    tool = next(r for r in rows if r["action"] == "manage_settings set")
    assert tool["outcome"] == "ok" and tool["detail"]["via"] == "assistant"


def test_the_assistant_reading_settings_leaves_nothing(db, monkeypatch):
    asyncio.run(_tool(monkeypatch, True, "manage_settings", {"action": "get", "key": "image_quality"}))
    assert _trail() == []


def test_an_admin_tool_a_non_admin_asked_for_is_a_refusal(db, monkeypatch):
    asyncio.run(_tool(monkeypatch, False, "manage_tokens", {"action": "create", "name": "x"}))
    [row] = _trail()
    assert (row["action"], row["actor"], row["outcome"]) == ("manage_tokens create", "ada", "refused")


def test_a_change_pantheon_makes_itself_says_system(db):
    from src.settings import load_settings, save_settings
    s = load_settings()
    s["image_gen_enabled"] = not s.get("image_gen_enabled")
    save_settings(s)
    save_settings(s)
    [row] = _trail()
    assert row["actor"] == "system" and row["detail"]["via"] == "system"


def test_a_restore_that_changes_many_settings_names_them_all(db):
    from src.settings import load_settings, save_settings
    s = load_settings()
    for n in range(95):
        s[f"made_up_{n}"] = n
    save_settings(s)
    named = [c["setting"] for r in _trail() for c in r["detail"]["changes"]]
    assert sorted(named) == sorted(f"made_up_{n}" for n in range(95))


def test_a_settings_file_that_cannot_be_read_is_not_guessed_about(db, tmp_path):
    from src.settings import _note_change, _stored
    (tmp_path / "settings.json").write_text("{not json")
    assert _stored(str(tmp_path / "settings.json"), {"a": 1}) is None
    _note_change("settings", None, {"a": 2})
    assert _trail() == []


# ── the request path itself ─────────────────────────────────────────────────

def _app(monkeypatch, written, *, handler):
    from src import events
    from src.audit_middleware import AdminAuditMiddleware
    monkeypatch.setattr(events, "record_admin_audit",
                        lambda action, **kw: written.append((action, kw)) or True)
    router = APIRouter(prefix="/api/things")
    router.add_api_route("/{thing_id}", handler, methods=["POST"])
    router.add_api_route("/{thing_id}/keys/{key}", handler, methods=["POST"])
    app = FastAPI()
    app.include_router(router)
    app.add_middleware(AdminAuditMiddleware)
    return TestClient(app, raise_server_exceptions=False)


def test_a_handler_that_breaks_is_recorded_as_an_error(monkeypatch):
    from src.audit_context import note_gate
    written = []

    def handler(thing_id: str):
        note_gate("admin", True)
        raise RuntimeError("boom")
    assert _app(monkeypatch, written, handler=handler).post("/api/things/7").status_code == 500
    [(action, kw)] = written
    assert action == "POST /api/things/{thing_id}" and kw["outcome"] == "error"


def test_a_recorder_that_breaks_does_not_break_the_answer(monkeypatch):
    from src import events
    from src.audit_context import note_gate

    def handler(thing_id: str):
        note_gate("admin", True)
        return {"ok": True}
    c = _app(monkeypatch, [], handler=handler)
    monkeypatch.setattr(events, "record_admin_audit", lambda *a, **k: 1 / 0)
    assert c.post("/api/things/7").json() == {"ok": True}


def test_a_part_of_the_path_that_is_a_secret_is_not_kept(monkeypatch):
    from src.audit_context import note_gate
    written = []

    def handler(thing_id: str, key: str = ""):
        note_gate("admin", True)
        return {}
    _app(monkeypatch, written, handler=handler).post("/api/things/7/keys/hunter2")
    [(action, kw)] = written
    assert action == "POST /api/things/{thing_id}/keys/{key}"
    assert "hunter2" not in json.dumps(kw) and kw["detail"]["ids"] == ["thing_id=7"]


def test_a_gate_asked_as_a_question_records_nothing(monkeypatch):
    """`runs_instance` decides what a page shows; nobody was let through or
    refused by it."""
    from core import middleware

    written = []

    def allowed(request: Request):
        from src.audit_context import note_gate
        note_gate("operator", True)
    monkeypatch.setattr(middleware, "require_operator", allowed)

    def handler(thing_id: str, request: Request):
        return {"runs": middleware.runs_instance(request)}
    assert _app(monkeypatch, written, handler=handler).post("/api/things/7").json() == {"runs": True}
    assert written == []


def test_a_person_who_left_before_the_answer_is_still_recorded(monkeypatch):
    """The change was made; the browser going away does not unmake it."""
    from src import audit_middleware as am, events
    from src.audit_context import note_gate
    written = []
    monkeypatch.setattr(events, "record_admin_audit", lambda action, **kw: written.append(action))

    async def app(scope, receive, send):
        note_gate("admin", True)
        await asyncio.sleep(30)

    async def go():
        scope = {"type": "http", "method": "DELETE", "path": "/api/x", "headers": [], "state": {}}
        task = asyncio.create_task(am.AdminAuditMiddleware(app)(scope, None, None))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.gather(*am._writing)
    asyncio.run(go())
    assert written == ["DELETE /api/x"]


def test_a_loop_a_request_started_is_not_that_person(db):
    """A poller started lazily by the first request carries its context for
    the life of the process. What it saves next week is Pantheon's doing."""
    from src.audit_middleware import AdminAuditMiddleware
    from src.settings import load_settings, save_settings
    later = []

    def flip():
        s = load_settings()
        s["image_gen_enabled"] = not s.get("image_gen_enabled")
        save_settings(s)

    async def poller(go):
        await go.wait()
        await asyncio.to_thread(flip)

    async def run():
        go = asyncio.Event()

        async def app(scope, receive, send):
            later.append(asyncio.create_task(poller(go)))
            await asyncio.to_thread(flip)
        await AdminAuditMiddleware(app)(
            {"type": "http", "method": "GET", "path": "/", "headers": [], "state": {"current_user": "ada"}},
            None, None)
        go.set()
        await later[0]
    asyncio.run(run())
    assert [r["actor"] for r in _trail()] == ["ada", "system"]
